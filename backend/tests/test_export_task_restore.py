"""All restore/crash probes operate only on temporary WAL databases and files."""
import asyncio
from contextlib import closing
import gzip
from pathlib import Path
import sqlite3
import zipfile
from uuid import uuid4
import pytest
from sqlalchemy import update
from app.models.user import User
from app.services.export_tasks.reader import prepare_export_database
from app.services.sqlite_restore import SQLiteRestoreManager, resolve_alembic_head
from tests.export_task_support import export_db
from tests.export_scheduler_support import setup_scheduler, enqueue, wait_status, wait_handle
from tests.test_export_task_admission import now


@pytest.mark.asyncio
async def test_import_cleanup_does_not_enter_reserved_restore(export_db, monkeypatch):
    import app.main as application
    import app.database as database
    from app.services.maintenance_service import MaintenanceCoordinator
    coordinator = MaintenanceCoordinator()
    monkeypatch.setattr(application, 'maintenance_coordinator', coordinator)
    monkeypatch.setattr(database, 'async_session_factory', export_db.factory)
    async with coordinator.reserve_operation('backup_restore'):
        assert await application._cleanup_smart_doc_sessions() is False
    assert await application._cleanup_smart_doc_sessions() is True


async def prepare_restore(environment, export_db, tmp_path):
    await prepare_export_database(export_db.factory)
    root = tmp_path / 'backups'
    root.mkdir(exist_ok=True)
    upload = tmp_path / 'uploads'
    upload.mkdir(exist_ok=True)
    def dump():
        with closing(sqlite3.connect(export_db.path)) as db:
            sql = '\n'.join(db.iterdump())
        path = root / 'snapshot.sql.gz'
        with gzip.open(path, 'wt', encoding='utf-8') as stream:
            stream.write(sql.replace("'test-1'", "'restored-user'"))
        return path
    source = await asyncio.to_thread(dump)
    revision = resolve_alembic_head(Path(__file__).resolve().parents[1] / 'alembic.ini', str(export_db.path))
    manager = SQLiteRestoreManager(live_db=export_db.path, upload_root=upload,
        backup_root=root, expected_revision=revision, max_sql_bytes=8 * 1024**2)
    prepared = await manager.prepare(source)
    return manager, prepared


@pytest.mark.asyncio
async def test_restore_revokes_history_and_old_files(export_db, tmp_path, monkeypatch):
    from app.services.export_tasks.restore_guard import ExportRestoreGuard
    from app.services.export_tasks.files import ExportArtifactExpired
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    completed = await enqueue(environment)
    await environment.scheduler.start()
    try:
        await wait_status(environment, completed, {'succeeded'})
    finally:
        await environment.scheduler.shutdown()
    queued = await enqueue(environment, 2)
    manager, prepared = await prepare_restore(environment, export_db, tmp_path)
    generation = environment.files.generation
    guard = ExportRestoreGuard(environment.files, environment.repository)
    operation = uuid4().hex
    async with environment.coordinator.enter('restore', 2):
        await guard.begin(operation)
        await manager.apply(prepared, export_db.engine.dispose)
        await guard.commit_restored(operation)
    assert environment.files.generation != generation
    old = await environment.repository.get_owned(1, completed.id)
    assert old.status == 'expired'
    with pytest.raises(ExportArtifactExpired):
        environment.files.acquire_read(old)
    assert (await environment.repository.get_owned(2, queued.id)).error_code == 'database_restored'
    async with export_db.factory() as db:
        assert (await db.get(User, 1)).username == 'restored-user'
        user = await db.get(User, 1)
    from app.services.export_tasks.service import ExportTaskService
    from app.services.export_tasks.files import ExportArtifactExpired
    downloads = ExportTaskService(environment.repository, export_db.factory,
        environment.files, environment.coordinator, environment.scheduler.limits)
    with pytest.raises(ExportArtifactExpired) as error:
        await downloads.acquire_download(user.id, completed.id)
    assert error.value.status_code == 410
    with closing(sqlite3.connect(export_db.path)) as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    assert not (environment.files.root / '.restore-intent.json').exists()


async def backup_context(environment, export_db, tmp_path, monkeypatch):
    import app.services.backup_service as module
    from app.services.backup_service import BackupService
    from app.services.export_tasks.restore_guard import ExportRestoreGuard
    from app.config import settings
    (tmp_path / 'backups').mkdir(exist_ok=True)
    (tmp_path / 'uploads').mkdir(exist_ok=True)
    monkeypatch.setattr(settings, 'BACKUP_DIR', str(tmp_path / 'backups'))
    monkeypatch.setattr(settings, 'SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS', 0.2)
    monkeypatch.setattr(module, 'async_session_factory', export_db.factory)
    monkeypatch.setattr(module, 'engine', export_db.engine)
    monkeypatch.setattr(module, 'maintenance_coordinator', environment.coordinator)
    service = BackupService()
    service.export_restore_guard = ExportRestoreGuard(environment.files, environment.repository)
    return service


async def make_backup(service, export_db, format):
    from app.models.backup import Backup
    if format == 'package':
        record = await service.create('export restore regression')
        with zipfile.ZipFile(record.path) as package:
            assert all('private' not in name and 'result.' not in name for name in package.namelist())
        return record
    path = service._backup_root / 'legacy.sql.gz'
    await service._backup_sqlite(path)
    async with export_db.factory.begin() as db:
        record = Backup(path=str(path), size_kb=1, note='temporary legacy')
        db.add(record)
    return record


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['package', 'legacy'])
async def test_real_backup_restore_revokes_export_records(export_db, tmp_path, monkeypatch, format):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    service = await backup_context(environment, export_db, tmp_path, monkeypatch)
    completed = await enqueue(environment)
    await environment.scheduler.start()
    try:
        await wait_status(environment, completed, {'succeeded'})
    finally:
        await environment.scheduler.shutdown()
    queued = await enqueue(environment, 2)
    record = await make_backup(service, export_db, format)
    generation = environment.files.generation
    async with export_db.factory.begin() as db:
        await db.execute(update(User).where(User.id == 1).values(username='after-backup'))
    await service.restore(record.id)
    assert environment.files.generation != generation
    assert (await environment.repository.get_owned(1, completed.id)).status == 'expired'
    assert (await environment.repository.get_owned(2, queued.id)).error_code == 'database_restored'
    async with export_db.factory() as db:
        assert (await db.get(User, 1)).username == 'test-1'
    assert not service.export_restore_guard.intent_path.exists()
    assert not environment.coordinator.is_maintenance


@pytest.mark.asyncio
async def test_restore_cancellation_waits_for_export_reconciliation(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    service = await backup_context(environment, export_db, tmp_path, monkeypatch)
    queued = await enqueue(environment)
    record = await make_backup(service, export_db, 'legacy')
    entered, release = asyncio.Event(), asyncio.Event()
    original = environment.repository.revoke_after_restore
    async def block_reconciliation(*args):
        entered.set()
        await release.wait()
        await original(*args)
    monkeypatch.setattr(environment.repository, 'revoke_after_restore', block_reconciliation)
    operation = asyncio.create_task(service.restore(record.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        operation.cancel()
        await asyncio.sleep(0)
        operation.cancel()
        await asyncio.sleep(0)
        assert not operation.done()
        assert environment.coordinator.is_maintenance
        assert service.export_restore_guard.intent_path.exists()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert (await environment.repository.get_owned(1, queued.id)).error_code == 'database_restored'
    assert not service.export_restore_guard.intent_path.exists()
    assert not environment.coordinator.is_maintenance


@pytest.mark.asyncio
async def test_failed_restore_reconciliation_latches_unavailable(export_db, tmp_path, monkeypatch):
    from sqlalchemy.exc import OperationalError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    service = await backup_context(environment, export_db, tmp_path, monkeypatch)
    await enqueue(environment)
    record = await make_backup(service, export_db, 'legacy')
    async def fail_commit(*args):
        raise OperationalError('injected commit failure', None, RuntimeError('fault'))
    monkeypatch.setattr(environment.repository, 'revoke_after_restore', fail_commit)
    with pytest.raises(OperationalError):
        await service.restore(record.id)
    assert environment.coordinator.is_unavailable
    assert service.export_restore_guard.intent_path.exists()
    restarted = setup_scheduler(export_db, tmp_path, monkeypatch)
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    with pytest.raises(ExportRuntimeSafetyError):
        await restarted.scheduler.start()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['before_swap', 'after_generation', 'after_commit'])
async def test_pending_restore_intent_never_reopens_queue(export_db, tmp_path, monkeypatch, stage):
    from app.services.export_tasks.restore_guard import ExportRestoreGuard
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    await enqueue(environment)
    guard = ExportRestoreGuard(environment.files, environment.repository)
    await guard.begin(uuid4().hex)
    if stage != 'before_swap':
        manager, prepared = await prepare_restore(environment, export_db, tmp_path)
        await manager.apply(prepared, export_db.engine.dispose)
        generation = environment.files.rotate_generation()
        if stage == 'after_commit':
            await environment.repository.revoke_after_restore(generation, now())
    restarted = setup_scheduler(export_db, tmp_path, monkeypatch)
    with pytest.raises(ExportRuntimeSafetyError):
        await restarted.scheduler.start()
    assert not restarted.runtime._runs


@pytest.mark.asyncio
async def test_live_export_drain_timeout_never_switches_database(export_db, tmp_path, monkeypatch):
    from app.services.maintenance_service import MaintenanceDrainTimeout
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    service = await backup_context(environment, export_db, tmp_path, monkeypatch)
    record = await make_backup(service, export_db, 'legacy')
    task = await enqueue(environment)
    await environment.scheduler.start()
    try:
        await wait_handle(environment)
        async with export_db.factory.begin() as db:
            await db.execute(update(User).where(User.id == 1).values(username='still-live'))
        with pytest.raises(MaintenanceDrainTimeout):
            await service.restore(record.id)
        assert not service.export_restore_guard.intent_path.exists()
        assert environment.runtime._runs
        async with export_db.factory() as db:
            assert (await db.get(User, 1)).username == 'still-live'
        await environment.repository.request_cancel(1, task.id, now())
        environment.scheduler.notify()
        await wait_status(environment, task, {'cancelled'})
        assert not environment.runtime._runs
    finally:
        await environment.scheduler.shutdown()


@pytest.mark.asyncio
async def test_backup_waits_until_active_export_really_exits(export_db, tmp_path, monkeypatch):
    from app.config import settings
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    service = await backup_context(environment, export_db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, 'SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS', 5)
    task = await enqueue(environment)
    await environment.scheduler.start()
    operation = None
    try:
        await wait_handle(environment)
        operation = asyncio.create_task(service.create('active export drain'))
        async with asyncio.timeout(3):
            while not environment.coordinator.background_admission_paused:
                await asyncio.sleep(0.01)
        assert not operation.done()
        assert not list(service._backup_root.glob('*.qbbackup'))
        await environment.repository.request_cancel(1, task.id, now())
        environment.scheduler.notify()
        record = await asyncio.wait_for(operation, 5)
        assert Path(record.path).is_file()
        assert not environment.runtime._runs
        assert (await environment.repository.get_owned(1, task.id)).status == 'cancelled'
    finally:
        if operation is not None and not operation.done():
            operation.cancel()
        await environment.scheduler.shutdown()
        if operation is not None:
            await asyncio.gather(operation, return_exceptions=True)


@pytest.mark.asyncio
async def test_crash_after_swap_before_reconcile_is_fail_closed(export_db, tmp_path, monkeypatch):
    from app.services.export_tasks.restore_guard import ExportRestoreGuard
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    queued = await enqueue(environment)
    manager, prepared = await prepare_restore(environment, export_db, tmp_path)
    guard = ExportRestoreGuard(environment.files, environment.repository)
    await guard.begin(uuid4().hex)
    await manager.apply(prepared, export_db.engine.dispose)
    restarted = setup_scheduler(export_db, tmp_path, monkeypatch)
    with pytest.raises(ExportRuntimeSafetyError):
        await restarted.scheduler.start()
    assert not restarted.scheduler.is_ready
    assert (await environment.repository.get_owned(1, queued.id)).status == 'queued'


@pytest.mark.asyncio
async def test_rolled_back_restore_keeps_original_queue(export_db, tmp_path, monkeypatch):
    from app.services.export_tasks.restore_guard import ExportRestoreGuard
    from app.services.sqlite_restore import RestoreRolledBackError, RestoreValidationError
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    queued = await enqueue(environment)
    manager, prepared = await prepare_restore(environment, export_db, tmp_path)
    original = manager.validate_database
    calls = 0
    def reject_first_live_check(path, **kwargs):
        nonlocal calls
        if Path(path) == export_db.path:
            calls += 1
            if calls == 1:
                raise RestoreValidationError('injected post-swap validation failure')
        return original(path, **kwargs)
    monkeypatch.setattr(manager, 'validate_database', reject_first_live_check)
    guard = ExportRestoreGuard(environment.files, environment.repository)
    operation, generation = uuid4().hex, environment.files.generation
    await guard.begin(operation)
    with pytest.raises(RestoreRolledBackError):
        await manager.apply(prepared, export_db.engine.dispose)
    await guard.rollback_verified(operation)
    assert environment.files.generation == generation
    assert (await environment.repository.get_owned(1, queued.id)).status == 'queued'
    async with export_db.factory() as db:
        assert (await db.get(User, 1)).username == 'test-1'
    assert not (environment.files.root / '.restore-intent.json').exists()
