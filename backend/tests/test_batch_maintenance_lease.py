"""Batch-import lease vs maintenance gate regression tests."""
from __future__ import annotations

import asyncio

import pytest

from app.services.maintenance_service import (
    MaintenanceConflict,
    MaintenanceCoordinator,
    maintenance_coordinator,
)


@pytest.mark.asyncio
async def test_batch_lease_blocks_manual_operations_and_allows_owner() -> None:
    coordinator = MaintenanceCoordinator()
    lease = await coordinator.begin_batch("batch-1")
    try:
        async def manual_operation() -> None:
            with pytest.raises(MaintenanceConflict, match="批量导入"):
                async with coordinator.reserve_operation("backup_create"):
                    pass
            with pytest.raises(MaintenanceConflict, match="批量导入"):
                async with coordinator.enter("backup_restore", drain_timeout=1):
                    pass

        await asyncio.create_task(manual_operation())

        async def batch_owner() -> None:
            await lease.adopt()
            async with coordinator.reserve_operation("backup_create"):
                pass
            async with coordinator.enter("backup_create", drain_timeout=1):
                assert coordinator.is_maintenance

        await asyncio.create_task(batch_owner())
    finally:
        await lease.release()


@pytest.mark.asyncio
async def test_begin_batch_rejects_maintenance_reservation_and_second_batch() -> None:
    coordinator = MaintenanceCoordinator()
    lease = await coordinator.begin_batch("batch-2")
    with pytest.raises(MaintenanceConflict):
        await coordinator.begin_batch("batch-3")
    await lease.release()

    async with coordinator.enter("backup_create", drain_timeout=1):
        with pytest.raises(MaintenanceConflict):
            await coordinator.begin_batch("batch-4")

    async with coordinator.reserve_operation("backup_create"):
        with pytest.raises(MaintenanceConflict):
            await coordinator.begin_batch("batch-5")

    final = await coordinator.begin_batch("batch-6")
    await final.release()
    assert coordinator.has_active_batch is False


@pytest.mark.asyncio
async def test_spawn_batch_releases_lease_and_allows_manual_operation(monkeypatch) -> None:
    from app.api import imports as imports_api
    from app.services.import_batch import worker

    async def fake_run(batch_id: str, *, generation: str, heartbeat=None) -> None:
        return None

    monkeypatch.setattr(worker, "run_batch", fake_run)
    await imports_api._spawn_batch("b" * 32)
    assert maintenance_coordinator.has_active_batch is True

    await asyncio.gather(*list(imports_api._batch_tasks))
    assert maintenance_coordinator.has_active_batch is False

    async with maintenance_coordinator.reserve_operation("backup_create"):
        pass


@pytest.mark.asyncio
async def test_spawn_batch_is_rejected_while_backup_reservation_is_held() -> None:
    from app.api import imports as imports_api

    with pytest.raises(MaintenanceConflict):
        async with maintenance_coordinator.reserve_operation("backup_create"):
            await imports_api._spawn_batch("c" * 32)

    assert maintenance_coordinator.has_active_batch is False
