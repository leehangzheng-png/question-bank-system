import pytest
from tests.export_task_support import export_db
from tests.export_scheduler_support import setup_scheduler, enqueue
from tests.test_export_task_admission import now


@pytest.mark.asyncio
async def test_expiry_generation_and_invalid_progress(export_db, tmp_path, monkeypatch):
    from datetime import timedelta
    from sqlalchemy import update
    from app.exceptions import ValidationError
    from app.models.export_task import ExportTask
    from app.services.export_tasks.contracts import ExportProgress
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    running = await enqueue(environment)
    claim = await environment.repository.claim_next(environment.files.generation, now())
    with pytest.raises(ValidationError):
        await environment.repository.update_progress(claim, ExportProgress(phase='reading', processed_count=0, total_count=2))
    await environment.repository.update_progress(claim, ExportProgress(phase='rendering', processed_count=1, total_count=1))
    with pytest.raises(ValidationError):
        await environment.repository.update_progress(claim, ExportProgress(phase='reading', processed_count=0, total_count=1))
    expired = await enqueue(environment, 2)
    wrong_generation = await enqueue(environment, 3)
    async with export_db.factory.begin() as db:
        await db.execute(update(ExportTask).where(ExportTask.id == expired.id).values(expires_at=now() - timedelta(seconds=1)))
        await db.execute(update(ExportTask).where(ExportTask.id == wrong_generation.id).values(runtime_generation='f' * 32))
    await environment.scheduler.reconcile(now())
    assert (await environment.repository.get_owned(1, running.id)).error_code == 'worker_interrupted'
    assert (await environment.repository.get_owned(2, expired.id)).status == 'expired'
    assert (await environment.repository.get_owned(3, wrong_generation.id)).error_code == 'generation_changed'


@pytest.mark.asyncio
async def test_pending_restore_intent_refuses_recovery(export_db, tmp_path, monkeypatch):
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    task = await enqueue(environment)
    (environment.files.root / '.restore-intent.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ExportRuntimeSafetyError, match='还原'):
        await environment.scheduler.start()
    assert not environment.scheduler.is_ready
    assert (await environment.repository.get_owned(1, task.id)).status == 'queued'


@pytest.mark.asyncio
async def test_multi_worker_configuration_refuses_export_start(export_db, tmp_path, monkeypatch):
    from app.config import settings
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, 'APP_WORKER_COUNT', 2)
    try:
        with pytest.raises(ExportRuntimeSafetyError, match='单'):
            await environment.scheduler.start()
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_reconcile_revokes_corrupt_completed_result(export_db, tmp_path, monkeypatch):
    from tests.export_scheduler_support import wait_status
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        completed = await wait_status(environment, task, {'succeeded'})
    finally:
        await environment.scheduler.shutdown()
    result = environment.files.root / completed.result_relative_name
    contents = result.read_bytes()
    result.write_bytes(contents.replace(b'1', b'9', 1))
    await environment.scheduler.reconcile(now())
    assert (await environment.repository.get_owned(1, task.id)).status == 'expired'


@pytest.mark.asyncio
async def test_restart_recovers_only_queued(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    interrupted = await enqueue(environment)
    queued = await enqueue(environment, user_id=2)
    await environment.repository.claim_next(environment.files.generation, now())
    async with environment.coordinator.reserve_operation('backup_create'):
        await environment.scheduler.start()
        try:
            value = await environment.repository.get_owned(1, interrupted.id)
            assert value.status == 'failed'
            assert value.error_code == 'worker_interrupted'
            assert (await environment.repository.get_owned(2, queued.id)).status == 'queued'
        finally:
            await environment.scheduler.shutdown()
