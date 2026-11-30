"""SQLite connection and request-session transaction contracts."""

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.database as app_database


def http_request():
    """get_db 需要 request 才能在响应前提交；契约测试直接调用时给个最小 scope。"""
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})


@pytest.mark.asyncio
async def test_sqlite_foreign_keys_are_enabled_on_new_and_recreated_connections(tmp_path):
    database = tmp_path / "foreign-keys.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
    app_database.install_sqlite_foreign_keys(engine)
    try:
        for _ in range(2):
            async with engine.connect() as connection:
                assert (await connection.execute(text("PRAGMA foreign_keys"))).scalar_one() == 1
            await engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_get_db_does_not_commit_without_a_started_transaction(tmp_path, monkeypatch):
    database = tmp_path / "read-only.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
    monkeypatch.setattr(
        app_database, "async_session_factory",
        async_sessionmaker(engine, expire_on_commit=False),
    )
    generator = app_database.get_db(http_request())
    session = await anext(generator)
    commits: list[int] = []
    event.listen(session.sync_session, "after_commit", lambda _session: commits.append(1))
    try:
        with pytest.raises(StopAsyncIteration):
            await anext(generator)
        assert commits == []
    finally:
        await generator.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_get_db_commits_flushed_writes_even_when_no_dirty_objects(tmp_path, monkeypatch):
    database = tmp_path / "write.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
    async with engine.begin() as connection:
        await connection.execute(text("CREATE TABLE items (value TEXT NOT NULL)"))
    monkeypatch.setattr(
        app_database, "async_session_factory",
        async_sessionmaker(engine, expire_on_commit=False),
    )
    generator = app_database.get_db(http_request())
    try:
        session = await anext(generator)
        await session.execute(text("INSERT INTO items VALUES ('kept')"))
        assert not session.new and not session.dirty and not session.deleted
        with pytest.raises(StopAsyncIteration):
            await anext(generator)
        async with engine.connect() as connection:
            assert (await connection.execute(text("SELECT value FROM items"))).scalar_one() == "kept"
    finally:
        await generator.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_get_db_rolls_back_when_commit_fails(tmp_path, monkeypatch):
    database = tmp_path / "failed-commit.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
    async with engine.begin() as connection:
        await connection.execute(text("CREATE TABLE items (value TEXT NOT NULL)"))
    monkeypatch.setattr(
        app_database,
        "async_session_factory",
        async_sessionmaker(engine, expire_on_commit=False),
    )
    generator = app_database.get_db(http_request())
    try:
        session = await anext(generator)
        await session.execute(text("INSERT INTO items VALUES ('discarded')"))

        def fail_commit(_session):
            raise RuntimeError("synthetic commit failure")

        event.listen(session.sync_session, "before_commit", fail_commit)
        with pytest.raises(RuntimeError, match="synthetic commit failure"):
            await anext(generator)
        async with engine.connect() as connection:
            assert (await connection.execute(text("SELECT value FROM items"))).all() == []
    finally:
        await generator.aclose()
        await engine.dispose()
