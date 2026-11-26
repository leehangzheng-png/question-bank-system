"""Authentication must not load a user's library or run bcrypt on the event loop."""
import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import _load_current_user
from app.models.paper import Paper
from app.repositories.paper_repo import PaperRepo
from app.services.auth_service import create_access_token
from tests.conftest import create_test_question, create_test_subject


@contextmanager
def captured_selects(engine):
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement.lower())

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)


@pytest.mark.asyncio
@pytest.mark.parametrize("paper_count", [0, 300])
async def test_identity_reads_only_identity_columns(db_session, test_engine, test_user, paper_count):
    db_session.add_all([Paper(user_id=test_user.id, title=f"Paper {i}") for i in range(paper_count)])
    await db_session.flush()
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=create_access_token({"sub": test_user.username})
    )
    async with AsyncSession(bind=await db_session.connection()) as fresh:
        with captured_selects(test_engine) as queries:
            user = await _load_current_user(credentials, fresh)
        assert len(queries) == 1
        assert "password_hash" not in queries[0]
        assert "papers" in inspect(user).unloaded
        assert "password_hash" in inspect(user).unloaded
        assert user.id == test_user.id and user.created_at is not None


@pytest.mark.asyncio
async def test_paper_page_never_loads_owner_or_other_pages(db_session, test_engine, test_user):
    timestamp = datetime(2026, 1, 1)
    papers = [Paper(user_id=test_user.id, title=f"Paper {i}", updated_at=timestamp) for i in range(300)]
    db_session.add_all(papers)
    await db_session.flush()
    expected = sorted([p.id for p in papers], reverse=True)[20:40]
    async with AsyncSession(bind=await db_session.connection()) as fresh:
        with captured_selects(test_engine) as queries:
            items, total = await PaperRepo().list_by_user(fresh, test_user.id, page=2, page_size=20)
        assert total == 300 and [p.id for p in items] == expected
        assert len(queries) == 2
        assert len(fresh.identity_map) == 20
        assert all("user" in inspect(p).unloaded for p in items)


@pytest.mark.asyncio
async def test_login_password_check_runs_off_event_loop(client, test_user, monkeypatch):
    from app.api import auth
    main_thread = threading.get_ident()
    threads = []

    def verify(*args):
        threads.append(threading.get_ident())
        return True

    monkeypatch.setattr(auth, "verify_password", verify)
    response = await client.post("/api/auth/login", json={"username": test_user.username, "password": "secret"})
    assert response.status_code == 200
    assert threads and threads[0] != main_thread


@pytest.mark.asyncio
async def test_share_password_hash_runs_off_event_loop(client, auth_headers, monkeypatch):
    from app.api import share
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject_id=subject["id"], headers=auth_headers)
    main_thread = threading.get_ident()
    threads = []

    def hashed(*args):
        threads.append(threading.get_ident())
        return "placeholder-hash"

    monkeypatch.setattr(share, "_hash_password", hashed)
    response = await client.post(f'/api/share/{question["id"]}', json={"password": "secret"}, headers=auth_headers)
    assert response.status_code == 200
    assert threads and threads[0] != main_thread


@pytest.mark.asyncio
async def test_cancelled_waiter_keeps_slot_until_worker_finishes():
    from app.exceptions import ServiceUnavailableError
    from app.services.password_work import PasswordWorkPool
    pool = PasswordWorkPool(max_workers=1)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()

    def blocked():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10), "worker was not released"

    task = asyncio.create_task(pool.run(blocked))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(ServiceUnavailableError):
            await pool.run(lambda: "must not run")
        shutdown = asyncio.create_task(pool.shutdown())
        await asyncio.sleep(0)
        assert not shutdown.done()
        with pytest.raises(ServiceUnavailableError):
            await pool.run(lambda: "closed")
        release.set()
        await asyncio.wait_for(shutdown, 3)
    finally:
        release.set()
        await pool.shutdown()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_worker_error_and_submit_error_release_capacity(monkeypatch):
    from app.services.password_work import PasswordWorkPool
    pool = PasswordWorkPool(max_workers=1)

    def failure(*args):
        raise ValueError("expected failure")

    try:
        with pytest.raises(ValueError, match="expected failure"):
            await pool.run(failure)
        assert await pool.run(lambda: 42) == 42
        with monkeypatch.context() as patch:
            patch.setattr(pool._executor, "submit", failure)
            with pytest.raises(ValueError, match="expected failure"):
                await pool.run(lambda: None)
        assert await pool.run(lambda: 43) == 43
    finally:
        await pool.shutdown()


@pytest.mark.asyncio
async def test_global_shutdown_refuses_new_work_until_drain_finishes():
    from app.exceptions import ServiceUnavailableError
    from app.services import password_work
    await password_work.shutdown_password_workers()
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()

    def blocked():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)

    work = asyncio.create_task(password_work.run_password_work(blocked))
    shutdown = None
    try:
        await asyncio.wait_for(entered.wait(), 3)
        shutdown = asyncio.create_task(password_work.shutdown_password_workers())
        await asyncio.sleep(0)
        with pytest.raises(ServiceUnavailableError):
            await password_work.run_password_work(lambda: "must not replace draining pool")
        assert not shutdown.done()
    finally:
        release.set()
        await work
        if shutdown is not None:
            await shutdown
        await password_work.shutdown_password_workers()


@pytest.mark.asyncio
async def test_busy_password_service_keeps_health_responsive(client, test_user, auth_headers, monkeypatch):
    from app.api import auth
    from app.services import password_work
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject_id=subject["id"], headers=auth_headers)
    await password_work.shutdown_password_workers()
    loop = asyncio.get_running_loop()
    entered = [asyncio.Event(), asyncio.Event()]
    release = threading.Event()
    calls = []

    def blocked(*args):
        index = len(calls)
        calls.append(threading.get_ident())
        loop.call_soon_threadsafe(entered[index].set)
        assert release.wait(10), "worker was not released"
        return True

    monkeypatch.setattr(auth, "verify_password", blocked)
    payload = {"username": test_user.username, "password": "secret"}
    requests = []
    try:
        for signal in entered:
            requests.append(asyncio.create_task(client.post("/api/auth/login", json=payload)))
            await asyncio.wait_for(signal.wait(), 3)
        busy = await client.post("/api/auth/login", json=payload)
        assert busy.status_code == 503
        busy_share = await client.post(f'/api/share/{question["id"]}', json={"password": "secret"}, headers=auth_headers)
        assert busy_share.status_code == 503
        health = await asyncio.wait_for(client.get("/api/health"), 3)
        assert health.status_code == 200, health.text
        assert not any(task.done() for task in requests)
        assert len(calls) == 2
    finally:
        release.set()
        responses = await asyncio.gather(*requests)
        await password_work.shutdown_password_workers()
    assert all(response.status_code == 200 for response in responses)
    assert await password_work.run_password_work(lambda: "restarted") == "restarted"
    await password_work.shutdown_password_workers()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint,limit", [("login", 5), ("share", 10), ("verify", 10)])
async def test_password_routes_rate_limit_before_computation(client, test_user, auth_headers, monkeypatch, endpoint, limit):
    from app.api import auth, share
    from app.limiter import limiter
    calls = []

    def check(*args):
        calls.append(1)
        return False

    def hashed(*args):
        calls.append(1)
        return "protected"

    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject_id=subject["id"], headers=auth_headers)
    url = "/api/auth/login"
    payload = {"username": test_user.username, "password": "wrong"}
    expected_status = 401
    monkeypatch.setattr(auth, "verify_password", check)
    if endpoint != "login":
        url = f'/api/share/{question["id"]}'
        payload = {"password": "secret"}
        expected_status = 200
        monkeypatch.setattr(share, "_hash_password", hashed)
        if endpoint == "verify":
            created = await client.post(url, json=payload, headers=auth_headers)
            url = f'/api/share/{created.json()["data"]["token"]}/verify'
            expected_status = 403
            monkeypatch.setattr(share, "_verify_share_password", check)
    calls.clear()
    limiter.reset()
    monkeypatch.setattr(limiter, "enabled", True)
    try:
        for _ in range(limit):
            response = await client.post(url, json=payload, headers=auth_headers)
            assert response.status_code == expected_status, response.text
        rejected = await client.post(url, json=payload, headers=auth_headers)
        assert rejected.status_code == 429, rejected.text
        alias = await client.post(url.replace("/api/", "/api/v1/", 1), json=payload, headers=auth_headers)
        assert alias.status_code == 429, alias.text
        if endpoint != "login":
            alternate = "/api/share/999999" if endpoint == "share" else "/api/share/different-token/verify"
            response = await client.post(alternate, json=payload, headers=auth_headers)
            assert response.status_code == 429, response.text
        assert len(calls) == limit
    finally:
        limiter.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["startup", "shutdown"])
async def test_password_workers_close_when_other_lifecycle_steps_fail(monkeypatch, stage):
    from app import main
    from app.services import password_work
    closed = []

    @asynccontextmanager
    async def failing_lifespan(app):
        if stage == "startup":
            raise RuntimeError(stage)
        yield
        raise RuntimeError(stage)

    async def close():
        closed.append(True)

    monkeypatch.setattr(main, "_application_lifespan", failing_lifespan)
    monkeypatch.setattr(password_work, "shutdown_password_workers", close)
    with pytest.raises(RuntimeError, match=stage):
        async with main.lifespan(main.app):
            pass
    assert closed == [True]


@pytest.mark.asyncio
async def test_startup_password_check_runs_off_event_loop(db_session, test_user, monkeypatch):
    from app.config import Settings
    from app.services import startup_security
    threads = []
    main_thread = threading.get_ident()

    @asynccontextmanager
    async def factory():
        yield db_session

    def check(*args):
        threads.append(threading.get_ident())
        return False

    monkeypatch.setattr(startup_security, "verify_password", check)
    assert not await startup_security.ensure_initial_admin(factory, Settings(_env_file=None))
    assert threads and threads[0] != main_thread
