import asyncio
import pytest
from app.services.maintenance_service import MaintenanceDrainTimeout
from tests.export_task_support import export_db
from tests.export_scheduler_support import setup_scheduler, enqueue, wait_handle, wait_status
from tests.test_export_task_admission import now


@pytest.mark.asyncio
async def test_maintenance_reservation_blocks_new_claim(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=True)
    task = await enqueue(environment)
    async with environment.coordinator.reserve_operation('backup_create'):
        await environment.scheduler.start()
        assert environment.coordinator.background_admission_paused
        await asyncio.sleep(0.6)
        assert (await environment.repository.get_owned(1, task.id)).status == 'queued'
        assert environment.coordinator.active_background_tasks == 0
    try:
        handle = await wait_handle(environment)
        assert environment.runtime.is_identity_alive(handle.identity)
        with pytest.raises(MaintenanceDrainTimeout):
            async with environment.coordinator.enter('backup_restore', 0.1):
                pytest.fail('maintenance entered before real child exit')
        assert environment.runtime.is_identity_alive(handle.identity)
        await environment.repository.request_cancel(1, task.id, now())
        environment.scheduler.notify()
        await wait_status(environment, task, {'cancelled'})
        async with environment.coordinator.enter('backup_restore', 1):
            assert environment.coordinator.active_background_tasks == 0
            assert environment.coordinator.active_requests == 0
    finally:
        await environment.scheduler.shutdown()
