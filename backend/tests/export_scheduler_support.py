import asyncio
from types import SimpleNamespace
from app.config import settings
from app.repositories.export_task_repo import ExportTaskRepository
from app.services.export_tasks.contracts import ExportTaskLimits
from app.services.export_tasks.files import ExportTaskFiles
from app.services.export_tasks.runtime import ExportProcessRuntime
from app.services.maintenance_service import MaintenanceCoordinator
from tests.test_export_task_admission import now, payload


def setup_scheduler(export_db, tmp_path, monkeypatch, *, probe=False, **updates):
    from app.services.export_tasks.scheduler import ExportTaskScheduler
    limits = ExportTaskLimits.from_settings(settings).model_copy(update=updates)
    files = ExportTaskFiles(tmp_path / 'private', limits)
    files.initialize()
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    coordinator = MaintenanceCoordinator()
    class ProbeRuntime(ExportProcessRuntime):
        def _command(self, *args):
            return super()._command(*args) + ['--probe']
    runtime = (ProbeRuntime if probe else ExportProcessRuntime)(files.root, limits)
    repository = ExportTaskRepository(export_db.factory, limits)
    scheduler = ExportTaskScheduler(repository, files, runtime, coordinator, limits)
    return SimpleNamespace(repository=repository, files=files, runtime=runtime,
                           coordinator=coordinator, scheduler=scheduler)


async def enqueue(environment, user_id=1):
    return await environment.repository.enqueue(user_id, 'test', payload(), (1,), environment.files.generation, now())


async def wait_status(environment, task, statuses, timeout=10):
    async with asyncio.timeout(timeout):
        while True:
            value = await environment.repository.get_owned(task.user_id, task.id)
            if value.status in statuses:
                return value
            await asyncio.sleep(0.025)


async def wait_handle(environment):
    async with asyncio.timeout(10):
        while not environment.runtime._runs:
            await asyncio.sleep(0.025)
        return next(iter(environment.runtime._runs.values())).handle
