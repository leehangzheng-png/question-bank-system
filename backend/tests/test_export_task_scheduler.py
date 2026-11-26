"""Scheduler exit/slot checks use real protected child processes."""
import asyncio
import pytest
from tests.export_task_support import export_db
from tests.export_scheduler_support import setup_scheduler, enqueue, wait_status, wait_handle
from tests.test_export_task_admission import now


@pytest.mark.asyncio
async def test_real_worker_publishes_only_after_successful_commit(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        final = await wait_status(environment, task, {'succeeded'})
        assert final.processed_count == 1
        lease = environment.files.acquire_read(final)
        try:
            assert '测试题 1' in lease.path.read_text(encoding='utf-8')
        finally:
            lease.release()
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_publication_commit_failure_cannot_report_success(export_db, tmp_path, monkeypatch):
    from sqlalchemy.exc import OperationalError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    original = environment.repository.finish
    async def refuse_success(claim, status, result, error_code, stamp):
        if status == 'succeeded':
            raise OperationalError('injected commit failure', {}, RuntimeError('test'))
        return await original(claim, status, result, error_code, stamp)
    monkeypatch.setattr(environment.repository, 'finish', refuse_success)
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        final = await wait_status(environment, task, {'failed'})
        assert final.result_relative_name is None
        assert (environment.files.root / task.id / 'result.json').exists()
        assert environment.coordinator.active_background_tasks == 0
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_worker_busy_health_remains_responsive(export_db, tmp_path, monkeypatch, client):
    import app.database as database
    from app.main import app
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    monkeypatch.setattr(database, 'engine', export_db.engine)
    monkeypatch.setattr(app.state, 'export_scheduler', environment.scheduler, raising=False)
    await enqueue(environment)
    await environment.scheduler.start()
    try:
        handle = await wait_handle(environment)
        async with asyncio.timeout(2):
            response = await client.get('/api/health')
        assert response.status_code == 200
        assert environment.runtime.is_identity_alive(handle.identity)
        environment.scheduler.unavailable_reason = 'worker_exit_unconfirmed'
        response = await client.get('/api/health')
        assert response.status_code == 503
        assert response.json()['data']['export_tasks'] == 'unavailable'
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['wrong_total', 'phase_regression'])
async def test_invalid_progress_messages_fail_real_worker(export_db, tmp_path, monkeypatch, mode):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    environment.scheduler.database_config['probe_mode'] = mode
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        final = await wait_status(environment, task, {'failed'})
        assert final.error_code == 'worker_protocol'
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_registry_cleanup_failure_does_not_override_confirmed_cancel(export_db, tmp_path, monkeypatch):
    from pathlib import Path
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    original = Path.unlink
    marker = environment.files.root / '.worker.json'
    def fail_marker(path, *args, **kwargs):
        if path == marker:
            raise OSError('injected registry cleanup failure')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail_marker)
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        handle = await wait_handle(environment)
        await environment.repository.request_cancel(1, task.id, now())
        environment.scheduler.notify()
        final = await wait_status(environment, task, {'cancelled', 'failed'})
        assert final.status == 'cancelled'
        assert not environment.runtime.is_identity_alive(handle.identity)
        assert not environment.runtime._runs
    finally:
        monkeypatch.setattr(Path, 'unlink', original)
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_single_slot_is_held_until_child_exit(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    first = await enqueue(environment)
    second = await enqueue(environment, user_id=2)
    await environment.scheduler.start()
    try:
        handle = await wait_handle(environment)
        assert environment.runtime.is_identity_alive(handle.identity)
        assert (await environment.repository.get_owned(2, second.id)).status == 'queued'
        assert environment.coordinator.active_background_tasks == 1
        await environment.repository.request_cancel(1, first.id, now())
        environment.scheduler.notify()
        await wait_status(environment, first, {'cancelled'})
        assert not environment.runtime.is_identity_alive(handle.identity)
        await wait_status(environment, second, {'running'})
        assert len(environment.runtime._runs) <= 1
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_hanging_worker_times_out_and_is_reaped(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True, timeout_seconds=2)
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        handle = await wait_handle(environment)
        final = await wait_status(environment, task, {'timed_out'})
        assert final.error_code == 'export_timeout'
        assert not environment.runtime.is_identity_alive(handle.identity)
        assert environment.coordinator.active_background_tasks == 0
    finally:
        await environment.scheduler.shutdown()
