"""SQLite 安全恢复服务与管理员 API 合约测试。"""

from __future__ import annotations

import asyncio
import gzip
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.api.backups as backups_api
import app.database as app_database
import app.dependencies as dependencies_module
import app.services.backup_service as backup_service_module
from app.config import settings
from app.database import Base
from app.main import app
from app.models.backup import Backup
from app.models.user import User
from app.services.auth_service import create_access_token, hash_password
from app.services.backup_service import BackupService
from app.services.backup_package import (
    BackupPackageLimitError,
    BackupPackageOperationError,
    BackupPackageValidationError,
)
from app.services.maintenance_service import (
    MaintenanceConflict,
    MaintenanceDrainTimeout,
    maintenance_coordinator,
)
from app.services.sqlite_restore import (
    RestoreRolledBackError,
    RestoreSwitchError,
    RestoreUnrecoverableError,
    RestoreValidationError,
    resolve_alembic_head,
)


@pytest_asyncio.fixture
async def isolated_restore_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    live_db = tmp_path / "data" / "question_bank.db"
    backup_root = tmp_path / "backups"
    upload_root = tmp_path / "uploads"
    live_db.parent.mkdir(parents=True)
    backup_root.mkdir()
    upload_root.mkdir()

    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(live_db))
    monkeypatch.setattr(settings, "BACKUP_DIR", str(backup_root))
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    monkeypatch.setattr(settings, "APP_WORKER_COUNT", 1)
    monkeypatch.setattr(settings, "SQLITE_RESTORE_MAX_SQL_MB", 8)
    monkeypatch.setattr(settings, "SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS", 1.0)

    engine = create_async_engine(f"sqlite+aiosqlite:///{live_db}")
    maker = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    expected_revision = resolve_alembic_head(
        Path(__file__).resolve().parents[1] / "alembic.ini",
        settings.database_url,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text("CREATE TABLE alembic_version(version_num TEXT NOT NULL)")
        )
        await connection.execute(
            text("INSERT INTO alembic_version VALUES (:revision)"),
            {"revision": expected_revision},
        )
        await connection.execute(text("CREATE TABLE marker(value TEXT NOT NULL)"))
        await connection.execute(text("INSERT INTO marker VALUES ('before')"))

    async with maker() as session:
        session.add_all(
            [
                User(
                    username="restore-admin",
                    password_hash=hash_password("restore-admin-password"),
                    role="admin",
                ),
                User(
                    username="restore-editor",
                    password_hash=hash_password("restore-editor-password"),
                    role="editor",
                ),
            ]
        )
        await session.commit()

    monkeypatch.setattr(app_database, "async_session_factory", maker)
    monkeypatch.setattr(app_database, "engine", engine)
    monkeypatch.setattr(backup_service_module, "async_session_factory", maker)
    monkeypatch.setattr(backup_service_module, "engine", engine)
    monkeypatch.setattr(dependencies_module, "async_session_factory", maker)

    service = BackupService()
    legacy_path = backup_root / "restore-api-test.sql.gz"
    await service._backup_sqlite(legacy_path)
    async with maker() as session:
        record = Backup(
            path=str(legacy_path),
            size_kb=int(legacy_path.stat().st_size / 1024),
            note="restore api test",
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE marker SET value='after'"))

    monkeypatch.setattr(backups_api, "backup_service", service)
    admin_token = create_access_token(
        {"sub": "restore-admin", "role": "admin"}
    )
    editor_token = create_access_token(
        {"sub": "restore-editor", "role": "editor"}
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://restore-test",
    ) as client:
        yield {
            "client": client,
            "record": record,
            "service": service,
            "maker": maker,
            "engine": engine,
            "live_db": live_db,
            "backup_root": backup_root,
            "admin_headers": {"Authorization": f"Bearer {admin_token}"},
            "editor_headers": {"Authorization": f"Bearer {editor_token}"},
        }

    await engine.dispose()


@pytest.mark.asyncio
async def test_backup_api_exposes_verified_format_fields(
    isolated_restore_api,
) -> None:
    context = isolated_restore_api
    client: httpx.AsyncClient = context["client"]
    headers = context["admin_headers"]

    legacy = await client.get(
        f"/api/v1/backups/{context['record'].id}",
        headers=headers,
    )
    created = await client.post(
        "/api/v1/backups/",
        json={"note": "package format"},
        headers=headers,
    )

    assert legacy.status_code == 200, legacy.text
    legacy_data = legacy.json()["data"]
    assert legacy_data["backup_format"] == "legacy_sql_gzip"
    assert legacy_data["includes_assets"] is False
    assert "path" not in legacy_data

    assert created.status_code == 200, created.text
    package_data = created.json()["data"]
    assert package_data["filename"].endswith(".qbbackup")
    assert package_data["backup_format"] == "package_v1"
    assert package_data["includes_assets"] is True
    assert "path" not in package_data

    listed = await client.get("/api/v1/backups/", headers=headers)
    assert listed.status_code == 200, listed.text
    formats = {
        item["id"]: (item["backup_format"], item["includes_assets"])
        for item in listed.json()["data"]
    }
    assert formats[context["record"].id] == ("legacy_sql_gzip", False)
    assert formats[package_data["id"]] == ("package_v1", True)


@pytest.mark.asyncio
async def test_backup_api_reports_suffix_magic_mismatch_without_path_leak(
    isolated_restore_api,
) -> None:
    context = isolated_restore_api
    mismatched = context["backup_root"] / "mismatched.qbbackup"
    with gzip.open(mismatched, "wt", encoding="utf-8") as stream:
        stream.write("not a package")
    async with context["maker"]() as session:
        record = Backup(path=str(mismatched), size_kb=1, note="mismatch")
        session.add(record)
        await session.commit()
        await session.refresh(record)

    response = await context["client"].get(
        f"/api/v1/backups/{record.id}",
        headers=context["admin_headers"],
    )

    assert response.status_code == 200
    assert response.json()["data"]["verification_state"] == "corrupt"
    assert str(context["backup_root"]) not in response.text


@pytest.mark.asyncio
async def test_verify_requires_admin_and_reports_corrupt_without_path_leak(
    isolated_restore_api,
) -> None:
    context = isolated_restore_api
    client = context["client"]
    created = await client.post(
        "/api/v1/backups/",
        json={"note": "tamper target"},
        headers=context["admin_headers"],
    )
    assert created.status_code == 200, created.text
    backup_id = created.json()["data"]["id"]
    path = f"/api/v1/backups/{backup_id}/verify"
    assert (await client.post(path)).status_code == 401
    assert (await client.post(path, headers=context["editor_headers"])).status_code == 403

    record = await context["service"].get_by_id(backup_id)
    backup_file = Path(record.path)
    original = backup_file.read_bytes()
    backup_file.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))

    response = await client.post(path, headers=context["admin_headers"])
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["verification_state"] == "corrupt"
    assert data["sha256"]
    assert "path" not in data
    assert str(context["backup_root"]) not in response.text

    listed = await client.get("/api/v1/backups/", headers=context["admin_headers"])
    assert listed.status_code == 200, listed.text
    state_by_id = {item["id"]: item["verification_state"] for item in listed.json()["data"]}
    assert state_by_id[backup_id] == "corrupt"


@pytest.mark.asyncio
async def test_missing_backup_does_not_break_list_and_is_not_restorable(
    isolated_restore_api,
) -> None:
    context = isolated_restore_api
    Path(context["record"].path).unlink()
    response = await context["client"].get(
        "/api/v1/backups/", headers=context["admin_headers"]
    )
    assert response.status_code == 200, response.text
    item = next(item for item in response.json()["data"] if item["id"] == context["record"].id)
    assert item["verification_state"] == "missing"
    assert str(context["backup_root"]) not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_status", "expected_code"),
    [
        (BackupPackageLimitError("secret limit"), 413, 413),
        (BackupPackageValidationError("secret validation"), 422, 422),
        (
            MaintenanceConflict("busy internal detail"),
            409,
            "database_operation_in_progress",
        ),
        (MaintenanceDrainTimeout("secret timeout"), 503, 503),
        (BackupPackageOperationError("secret publish path"), 503, 503),
        (OSError("secret dump path"), 503, 503),
    ],
)
async def test_create_backup_maps_failures_without_internal_details(
    isolated_restore_api,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    expected_status: int,
    expected_code: int | str,
) -> None:
    context = isolated_restore_api

    async def fail_create(note: str):
        del note
        raise failure

    monkeypatch.setattr(context["service"], "create", fail_create)
    response = await context["client"].post(
        "/api/v1/backups/",
        json={"note": "failure mapping"},
        headers=context["admin_headers"],
    )

    assert response.status_code == expected_status
    assert response.json()["code"] == expected_code
    assert "secret" not in response.text
    assert "internal" not in response.text


@pytest.mark.asyncio
async def test_restore_requires_admin_and_restores_real_isolated_database(
    isolated_restore_api,
) -> None:
    context = isolated_restore_api
    client: httpx.AsyncClient = context["client"]
    backup_id = context["record"].id
    path = f"/api/v1/backups/{backup_id}/restore"

    assert (await client.post(path)).status_code == 401
    assert (
        await client.post(path, headers=context["editor_headers"])
    ).status_code == 403
    response = await client.post(path, headers=context["admin_headers"])

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["backup_id"] == backup_id
    assert data["backup_format"] == "legacy_sql_gzip"
    assert data["restored_asset_count"] == 0
    assert data["reused_asset_count"] == 0
    assert data["rolled_back"] is False
    assert data["validation"]["integrity"] == "ok"
    assert data["validation"]["revision"]
    assert data["snapshot_id"].startswith("pre-restore/")
    assert "\\" not in data["snapshot_id"]
    assert str(context["backup_root"]) not in response.text
    with closing(sqlite3.connect(context["live_db"])) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone() == (
            "before",
        )
    assert (context["backup_root"] / data["snapshot_id"]).exists()


@pytest.mark.asyncio
async def test_restore_maps_missing_and_invalid_backup(
    isolated_restore_api,
) -> None:
    context = isolated_restore_api
    client: httpx.AsyncClient = context["client"]
    headers = context["admin_headers"]

    missing = await client.post("/api/v1/backups/999999/restore", headers=headers)
    assert missing.status_code == 404
    assert str(context["backup_root"]) not in missing.text

    invalid_path = context["backup_root"] / "invalid.sql.gz"
    with gzip.open(invalid_path, "wt", encoding="utf-8") as stream:
        stream.write("CREATE TABLE only_one(value TEXT);")
    async with context["maker"]() as session:
        invalid_record = Backup(path=str(invalid_path), size_kb=1, note="invalid")
        session.add(invalid_record)
        await session.commit()
        await session.refresh(invalid_record)
        invalid_id = invalid_record.id

    invalid = await client.post(
        f"/api/v1/backups/{invalid_id}/restore",
        headers=headers,
    )
    assert invalid.status_code == 422
    assert invalid.json()["code"] == 422
    assert str(context["live_db"]) not in invalid.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_status"),
    [
        (BackupPackageLimitError("package too large"), 413),
        (BackupPackageValidationError("invalid package"), 422),
        (BackupPackageOperationError("package I/O"), 503),
        (OSError("package filesystem"), 503),
        (MaintenanceConflict("busy"), 409),
        (MaintenanceDrainTimeout("drain timeout"), 503),
        (RestoreSwitchError("switch failed"), 503),
        (
            RestoreRolledBackError(
                Path("snapshot.db"),
                Path("failed.db"),
            ),
            503,
        ),
        (RestoreUnrecoverableError(Path("snapshot.db"), "rollback failed"), 503),
    ],
)
async def test_restore_maps_operational_failures(
    isolated_restore_api,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    expected_status: int,
) -> None:
    context = isolated_restore_api

    async def fail_restore(backup_id: int):
        raise failure

    monkeypatch.setattr(context["service"], "restore", fail_restore)
    response = await context["client"].post(
        f"/api/v1/backups/{context['record'].id}/restore",
        headers=context["admin_headers"],
    )

    assert response.status_code == expected_status
    if isinstance(failure, MaintenanceConflict):
        assert response.json()["code"] == "database_operation_in_progress"
    assert "snapshot.db" not in response.text
    assert "failed.db" not in response.text


@pytest.mark.asyncio
async def test_restore_rejects_multi_worker_deployment(
    isolated_restore_api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = isolated_restore_api
    monkeypatch.setattr(settings, "APP_WORKER_COUNT", 2)

    response = await context["client"].post(
        f"/api/v1/backups/{context['record'].id}/restore",
        headers=context["admin_headers"],
    )

    assert response.status_code == 409


@pytest.mark.asyncio
async def test_second_restore_is_rejected_before_duplicate_preparation(
    isolated_restore_api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = isolated_restore_api
    prepare_started = asyncio.Event()
    allow_prepare_to_finish = asyncio.Event()

    class BlockingRestoreManager:
        prepare_calls = 0
        discard_calls = 0

        def __init__(self, **kwargs) -> None:
            del kwargs

        async def prepare(self, backup_path: Path):
            del backup_path
            type(self).prepare_calls += 1
            prepare_started.set()
            await allow_prepare_to_finish.wait()
            return object()

        def discard(self, prepared) -> None:
            del prepared
            type(self).discard_calls += 1

    monkeypatch.setattr(
        backup_service_module,
        "SQLiteRestoreManager",
        BlockingRestoreManager,
    )
    path = f"/api/v1/backups/{context['record'].id}/restore"
    first = asyncio.create_task(
        context["client"].post(path, headers=context["admin_headers"])
    )
    await prepare_started.wait()
    try:
        second = await context["client"].post(
            path,
            headers=context["admin_headers"],
        )
        assert second.status_code == 409
        assert BlockingRestoreManager.prepare_calls == 1
    finally:
        first.cancel()
        await asyncio.sleep(0)
        assert not first.done()
        allow_prepare_to_finish.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert BlockingRestoreManager.discard_calls == 1


@pytest.mark.asyncio
async def test_health_reports_maintenance_readiness(
    isolated_restore_api,
) -> None:
    client: httpx.AsyncClient = isolated_restore_api["client"]

    async with maintenance_coordinator.enter("sqlite_restore", drain_timeout=1):
        response = await client.get("/api/v1/health")

    assert response.status_code == 503
    assert response.json()["data"]["status"] == "maintenance"


@pytest.mark.asyncio
async def test_backup_and_restore_reject_active_batch_import(isolated_restore_api) -> None:
    context = isolated_restore_api
    client: httpx.AsyncClient = context["client"]
    headers = context["admin_headers"]
    lease = await maintenance_coordinator.begin_batch("batch-api-test")
    try:
        created = await client.post(
            "/api/v1/backups/",
            json={"note": "must be blocked"},
            headers=headers,
        )
        assert created.status_code == 409, created.text
        created_body = created.json()
        assert created_body["code"] == "database_operation_in_progress"
        assert "批量导入" in created_body["msg"]

        restored = await client.post(
            f"/api/v1/backups/{context['record'].id}/restore",
            headers=headers,
        )
        assert restored.status_code == 409, restored.text
        restored_body = restored.json()
        assert restored_body["code"] == "database_operation_in_progress"
        assert "批量导入" in restored_body["msg"]
    finally:
        await lease.release()
