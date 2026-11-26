"""单进程数据库维护闸门与 ASGI 中间件测试。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest
from fastapi import FastAPI

from app.middleware.logging import RequestLoggingMiddleware
from app.middleware.maintenance import MaintenanceModeMiddleware
from app.services.maintenance_service import (
    MaintenanceConflict,
    MaintenanceCoordinator,
    MaintenanceDrainTimeout,
    MaintenanceRejected,
)


async def hold_request(
    coordinator: MaintenanceCoordinator,
    release: asyncio.Event,
) -> None:
    async with coordinator.request_scope("GET", "/api/v1/questions/"):
        await release.wait()


async def enter_maintenance(coordinator: MaintenanceCoordinator) -> None:
    async with coordinator.enter("sqlite_restore", drain_timeout=1):
        return None


async def wait_until(
    predicate: Callable[[], bool],
    attempts: int = 100,
) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition did not become true")


@pytest.mark.asyncio
async def test_maintenance_waits_for_inflight_then_blocks_new_requests() -> None:
    coordinator = MaintenanceCoordinator()
    release = asyncio.Event()
    in_flight = asyncio.create_task(hold_request(coordinator, release))
    await wait_until(lambda: coordinator.active_requests == 1)

    owner = asyncio.create_task(enter_maintenance(coordinator))
    await wait_until(lambda: coordinator.is_maintenance)
    assert not owner.done()
    with pytest.raises(MaintenanceRejected):
        async with coordinator.request_scope("GET", "/api/v1/questions/"):
            pass

    release.set()
    await owner
    await in_flight
    assert not coordinator.is_maintenance


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/backups/",
        "/api/v1/backups/1/restore",
    ],
)
async def test_database_operation_owner_does_not_wait_for_its_own_request_scope(
    path: str,
) -> None:
    coordinator = MaintenanceCoordinator()

    async with coordinator.request_scope("POST", path):
        async with coordinator.reserve_operation("backup_create"):
            async with coordinator.enter("backup_create", drain_timeout=0.1):
                assert coordinator.is_maintenance


@pytest.mark.asyncio
async def test_second_restore_is_conflict_not_queue() -> None:
    coordinator = MaintenanceCoordinator()

    async with coordinator.enter("sqlite_restore", drain_timeout=1):
        with pytest.raises(MaintenanceConflict):
            async with coordinator.enter("sqlite_restore", drain_timeout=1):
                pass
        with pytest.raises(MaintenanceConflict):
            async with coordinator.request_scope(
                "POST",
                "/api/v1/backups/2/restore",
            ):
                pass


@pytest.mark.asyncio
async def test_restore_reservation_rejects_second_restore_before_maintenance() -> None:
    coordinator = MaintenanceCoordinator()
    release = asyncio.Event()
    reserved = asyncio.Event()

    async def hold_reservation() -> None:
        async with coordinator.reserve_restore():
            reserved.set()
            await release.wait()

    first = asyncio.create_task(hold_reservation())
    await reserved.wait()
    try:
        with pytest.raises(MaintenanceConflict):
            async with coordinator.reserve_restore():
                pass
        assert not coordinator.is_maintenance
    finally:
        release.set()
        await first


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_reason", "second_reason"),
    [
        ("backup_create", "backup_create"),
        ("backup_create", "backup_restore"),
        ("backup_restore", "backup_create"),
    ],
)
async def test_database_operation_reservation_rejects_overlap_immediately(
    first_reason: str,
    second_reason: str,
) -> None:
    coordinator = MaintenanceCoordinator()
    release = asyncio.Event()
    reserved = asyncio.Event()

    async def hold_reservation() -> None:
        async with coordinator.reserve_operation(first_reason) as operation_id:
            assert len(operation_id) == 32
            reserved.set()
            await release.wait()

    first = asyncio.create_task(hold_reservation())
    await reserved.wait()
    try:
        with pytest.raises(MaintenanceConflict, match="数据库操作"):
            async with coordinator.reserve_operation(second_reason):
                pass
    finally:
        release.set()
        await first


@pytest.mark.asyncio
async def test_database_operation_reservation_releases_after_all_exit_paths() -> None:
    coordinator = MaintenanceCoordinator()

    async with coordinator.reserve_operation("backup_create") as first_id:
        assert first_id

    with pytest.raises(RuntimeError, match="simulated"):
        async with coordinator.reserve_operation("backup_restore"):
            raise RuntimeError("simulated")

    entered = asyncio.Event()

    async def cancel_me() -> None:
        async with coordinator.reserve_operation("backup_create"):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(cancel_me())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with coordinator.reserve_operation("backup_restore") as final_id:
        assert final_id not in {first_id}


@pytest.mark.asyncio
async def test_maintenance_gate_releases_after_exception_and_cancellation() -> None:
    coordinator = MaintenanceCoordinator()

    with pytest.raises(RuntimeError, match="simulated"):
        async with coordinator.enter("backup_create", drain_timeout=1):
            raise RuntimeError("simulated")
    assert not coordinator.is_maintenance

    entered = asyncio.Event()

    async def cancel_me() -> None:
        async with coordinator.enter("backup_create", drain_timeout=1):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(cancel_me())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not coordinator.is_maintenance
    async with coordinator.request_scope("GET", "/api/v1/questions/"):
        pass


@pytest.mark.asyncio
async def test_database_operation_reservation_rejects_unknown_reason() -> None:
    coordinator = MaintenanceCoordinator()

    with pytest.raises(ValueError, match="数据库操作类型"):
        async with coordinator.reserve_operation("arbitrary-user-input"):
            pass


@pytest.mark.asyncio
async def test_drain_timeout_reopens_traffic() -> None:
    coordinator = MaintenanceCoordinator()
    release = asyncio.Event()
    in_flight = asyncio.create_task(hold_request(coordinator, release))
    await wait_until(lambda: coordinator.active_requests == 1)

    with pytest.raises(MaintenanceDrainTimeout):
        async with coordinator.enter("sqlite_restore", drain_timeout=0.01):
            pass

    assert not coordinator.is_maintenance
    release.set()
    await in_flight


@pytest.mark.asyncio
async def test_unrecoverable_latch_keeps_traffic_unavailable() -> None:
    coordinator = MaintenanceCoordinator()

    async with coordinator.enter("sqlite_restore", drain_timeout=1) as lease:
        lease.hold_unavailable("rollback failed")

    assert coordinator.is_maintenance
    assert coordinator.is_unavailable
    assert coordinator.reason == "rollback failed"
    with pytest.raises(MaintenanceRejected):
        async with coordinator.request_scope("GET", "/api/v1/questions/"):
            pass


def make_test_app(coordinator: MaintenanceCoordinator) -> FastAPI:
    app = FastAPI()
    app.add_middleware(MaintenanceModeMiddleware, coordinator=coordinator)
    # Starlette 后添加的中间件先处理请求，日志层须先建立 request_id。
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/api/v1/questions/")
    async def questions() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"status": "maintenance"}

    @app.post("/api/v1/backups/{backup_id}/restore")
    async def restore(backup_id: int) -> dict[str, int]:
        return {"backup_id": backup_id}

    @app.post("/api/v1/backups/")
    async def create_backup() -> dict[str, bool]:
        return {"created": True}

    @app.get("/api/v1/backups/")
    async def list_backups() -> list[object]:
        return []

    @app.delete("/api/v1/backups/{backup_id}")
    async def delete_backup(backup_id: int) -> dict[str, int]:
        return {"backup_id": backup_id}

    return app


@pytest.mark.asyncio
async def test_middleware_rejects_traffic_but_allows_health_and_reports_ids() -> None:
    coordinator = MaintenanceCoordinator()
    app = make_test_app(coordinator)
    transport = httpx.ASGITransport(app=app)
    request_id = "18b3e038-67d0-4861-9333-568610549bef"

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        async with coordinator.enter("sqlite_restore", drain_timeout=1):
            blocked = await client.get(
                "/api/v1/questions/",
                headers={"X-Request-ID": request_id},
            )
            health = await client.get("/api/v1/health")
            restore_conflict = await client.post("/api/v1/backups/2/restore")
            create_conflict = await client.post("/api/v1/backups/")
            list_blocked = await client.get("/api/v1/backups/")
            delete_blocked = await client.delete("/api/v1/backups/2")

    assert blocked.status_code == 503
    assert blocked.json()["code"] == "maintenance_mode"
    assert blocked.json()["request_id"] == request_id
    assert blocked.headers["X-Request-ID"] == request_id
    assert health.status_code == 200
    assert health.json()["status"] == "maintenance"
    for conflict in (restore_conflict, create_conflict):
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "database_operation_in_progress"
        assert conflict.json()["request_id"] == conflict.headers["X-Request-ID"]
    for response in (list_blocked, delete_blocked):
        assert response.status_code == 503
        assert response.json()["code"] == "maintenance_mode"
