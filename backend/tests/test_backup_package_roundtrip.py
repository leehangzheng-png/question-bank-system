"""版本化备份包的数据库与图片完整往返测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import zipfile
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
from app.services.backup_package import BackupPackageManager
from app.services.backup_service import BackupService
from app.services.sqlite_restore import SQLiteRestoreManager, resolve_alembic_head


@pytest_asyncio.fixture
async def roundtrip_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    live_db = tmp_path / "data" / "question_bank.db"
    backup_root = tmp_path / "backups"
    upload_root = tmp_path / "uploads"
    image_path = upload_root / "q" / "1" / "proof.png"
    live_db.parent.mkdir(parents=True)
    backup_root.mkdir()
    image_path.parent.mkdir(parents=True)
    original_image = b"complete-backup-image\x00\xff"
    image_path.write_bytes(original_image)
    image_sha256 = hashlib.sha256(original_image).hexdigest()

    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(live_db))
    monkeypatch.setattr(settings, "BACKUP_DIR", str(backup_root))
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    monkeypatch.setattr(settings, "APP_WORKER_COUNT", 1)
    monkeypatch.setattr(settings, "SQLITE_RESTORE_MAX_SQL_MB", 8)
    monkeypatch.setattr(settings, "SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS", 1.0)

    isolated_engine = create_async_engine(f"sqlite+aiosqlite:///{live_db}")
    maker = async_sessionmaker(
        bind=isolated_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    revision = resolve_alembic_head(
        Path(__file__).resolve().parents[1] / "alembic.ini",
        settings.database_url,
    )
    async with isolated_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text("CREATE TABLE alembic_version(version_num TEXT NOT NULL)")
        )
        await connection.execute(
            text("INSERT INTO alembic_version VALUES (:revision)"),
            {"revision": revision},
        )
        await connection.execute(
            text(
                "INSERT INTO subjects (id, name, parent_id, sort, created_at) "
                "VALUES (1, 'Math', NULL, 0, CURRENT_TIMESTAMP)"
            )
        )
        await connection.execute(
            text(
                "INSERT INTO questions "
                "(id, type, subject_id, difficulty, content, options, answer, "
                "explanation, images, content_hash, created_at, updated_at) "
                "VALUES (1, 1, 1, 3, 'restorable question', '[]', '\"A\"', "
                "NULL, :images, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"images": json.dumps(["q/1/proof.png"])},
        )

    async with maker() as session:
        session.add(
            User(
                username="roundtrip-admin",
                password_hash=hash_password("roundtrip-admin-password"),
                role="admin",
            )
        )
        await session.commit()

    monkeypatch.setattr(app_database, "async_session_factory", maker)
    monkeypatch.setattr(app_database, "engine", isolated_engine)
    monkeypatch.setattr(backup_service_module, "async_session_factory", maker)
    monkeypatch.setattr(backup_service_module, "engine", isolated_engine)
    monkeypatch.setattr(dependencies_module, "async_session_factory", maker)
    service = BackupService()
    monkeypatch.setattr(backups_api, "backup_service", service)
    token = create_access_token({"sub": "roundtrip-admin", "role": "admin"})
    headers = {"Authorization": f"Bearer {token}"}

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://roundtrip-test",
        ) as client:
            yield {
                "client": client,
                "headers": headers,
                "service": service,
                "maker": maker,
                "engine": isolated_engine,
                "live_db": live_db,
                "backup_root": backup_root,
                "upload_root": upload_root,
                "image_path": image_path,
                "original_image": original_image,
                "image_sha256": image_sha256,
                "revision": revision,
            }
    finally:
        await isolated_engine.dispose()


async def create_package(context: dict) -> int:
    response = await context["client"].post(
        "/api/v1/backups/",
        json={"note": "roundtrip"},
        headers=context["headers"],
    )
    assert response.status_code == 200, response.text
    return int(response.json()["data"]["id"])


@pytest.mark.asyncio
async def test_package_roundtrip_restores_question_and_original_image(
    roundtrip_context,
) -> None:
    context = roundtrip_context
    backup_id = await create_package(context)
    async with context["maker"]() as session:
        await session.execute(text("DELETE FROM questions WHERE id = 1"))
        await session.commit()
    context["image_path"].unlink()

    response = await context["client"].post(
        f"/api/v1/backups/{backup_id}/restore",
        headers=context["headers"],
    )

    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["backup_format"] == "package_v1"
    assert result["restored_asset_count"] == 1
    assert result["reused_asset_count"] == 0
    assert result["rolled_back"] is False
    assert result["validation"]["integrity"] == "ok"
    assert result["validation"]["asset_count"] == 1

    with sqlite3.connect(context["live_db"]) as connection:
        restored = connection.execute(
            "SELECT content, images FROM questions WHERE id = 1"
        ).fetchone()
    assert restored == (
        "restorable question",
        json.dumps(["q/1/proof.png"]),
    )
    restored_image = context["image_path"].read_bytes()
    assert restored_image == context["original_image"]
    assert hashlib.sha256(restored_image).hexdigest() == context["image_sha256"]


@pytest.mark.asyncio
async def test_package_restore_reuses_equal_existing_image(
    roundtrip_context,
) -> None:
    context = roundtrip_context
    backup_id = await create_package(context)
    async with context["maker"]() as session:
        await session.execute(
            text("UPDATE questions SET content = 'changed after backup' WHERE id = 1")
        )
        await session.commit()

    response = await context["client"].post(
        f"/api/v1/backups/{backup_id}/restore",
        headers=context["headers"],
    )

    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["restored_asset_count"] == 0
    assert result["reused_asset_count"] == 1
    assert context["image_path"].read_bytes() == context["original_image"]
    with sqlite3.connect(context["live_db"]) as connection:
        content = connection.execute(
            "SELECT content FROM questions WHERE id = 1"
        ).fetchone()
    assert content == ("restorable question",)


@pytest.mark.asyncio
async def test_package_restore_rejects_conflicting_image_before_database_switch(
    roundtrip_context,
) -> None:
    context = roundtrip_context
    backup_id = await create_package(context)
    async with context["maker"]() as session:
        await session.execute(
            text("UPDATE questions SET content = 'must remain live' WHERE id = 1")
        )
        await session.commit()
    conflicting_bytes = b"current-valid-but-different-image"
    context["image_path"].write_bytes(conflicting_bytes)

    response = await context["client"].post(
        f"/api/v1/backups/{backup_id}/restore",
        headers=context["headers"],
    )

    assert response.status_code == 422
    assert context["image_path"].read_bytes() == conflicting_bytes
    with sqlite3.connect(context["live_db"]) as connection:
        content = connection.execute(
            "SELECT content FROM questions WHERE id = 1"
        ).fetchone()
    assert content == ("must remain live",)


@pytest.mark.asyncio
async def test_package_restore_rejects_manifest_revision_before_maintenance(
    roundtrip_context,
) -> None:
    context = roundtrip_context
    backup_id = await create_package(context)
    record = await context["service"].get_by_id(backup_id)
    assert record is not None
    package_path = Path(record.path)
    with zipfile.ZipFile(package_path, "r") as archive:
        members = {info.filename: archive.read(info) for info in archive.infolist()}
    manifest = json.loads(members["manifest.json"])
    manifest["database"]["alembic_revision"] = "not-the-application-head"
    members["manifest.json"] = json.dumps(
        manifest,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    replacement = package_path.with_suffix(".replacement")
    with zipfile.ZipFile(replacement, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    replacement.replace(package_path)
    async with context["maker"]() as session:
        await session.execute(
            text("UPDATE questions SET content = 'revision guard live' WHERE id = 1")
        )
        await session.commit()

    response = await context["client"].post(
        f"/api/v1/backups/{backup_id}/restore",
        headers=context["headers"],
    )

    assert response.status_code == 422
    assert context["image_path"].read_bytes() == context["original_image"]
    with sqlite3.connect(context["live_db"]) as connection:
        content = connection.execute(
            "SELECT content FROM questions WHERE id = 1"
        ).fetchone()
    assert content == ("revision guard live",)


@pytest.mark.asyncio
async def test_legacy_restore_requires_referenced_live_image(
    roundtrip_context,
) -> None:
    context = roundtrip_context
    legacy_path = context["backup_root"] / "legacy-with-image.sql.gz"
    await context["service"]._backup_sqlite(legacy_path)
    async with context["maker"]() as session:
        record = Backup(
            path=str(legacy_path),
            size_kb=int(legacy_path.stat().st_size / 1024),
            note="legacy image requirement",
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)
        backup_id = record.id
        await session.execute(
            text("UPDATE questions SET content = 'legacy live state' WHERE id = 1")
        )
        await session.commit()
    context["image_path"].unlink()

    response = await context["client"].post(
        f"/api/v1/backups/{backup_id}/restore",
        headers=context["headers"],
    )

    assert response.status_code == 422
    with sqlite3.connect(context["live_db"]) as connection:
        content = connection.execute(
            "SELECT content FROM questions WHERE id = 1"
        ).fetchone()
    assert content == ("legacy live state",)


@pytest.mark.asyncio
async def test_package_restore_cancellation_settles_to_valid_restored_state(
    roundtrip_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = roundtrip_context
    backup_id = await create_package(context)
    async with context["maker"]() as session:
        await session.execute(text("DELETE FROM questions WHERE id = 1"))
        await session.commit()
    context["image_path"].unlink()
    install_started = asyncio.Event()
    allow_install = asyncio.Event()

    class BlockingPackageManager(BackupPackageManager):
        async def install_assets(self, prepared, upload_root):
            install_started.set()
            await allow_install.wait()
            return await super().install_assets(prepared, upload_root)

    monkeypatch.setattr(
        backup_service_module,
        "BackupPackageManager",
        BlockingPackageManager,
    )
    task = asyncio.create_task(context["service"].restore(backup_id))
    await install_started.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    allow_install.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    with sqlite3.connect(context["live_db"]) as connection:
        restored = connection.execute(
            "SELECT content FROM questions WHERE id = 1"
        ).fetchone()
    assert restored == ("restorable question",)
    assert context["image_path"].read_bytes() == context["original_image"]


@pytest.mark.asyncio
async def test_package_database_switch_failure_preserves_database_and_safe_asset(
    roundtrip_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = roundtrip_context
    backup_id = await create_package(context)
    async with context["maker"]() as session:
        await session.execute(text("DELETE FROM questions WHERE id = 1"))
        await session.commit()
    context["image_path"].unlink()

    class FailingSwitchManager(SQLiteRestoreManager):
        def __init__(self, **kwargs) -> None:
            def fail_replace(source: Path, destination: Path) -> None:
                del source, destination
                raise OSError("simulated database switch failure")

            super().__init__(**kwargs, replace_file=fail_replace)

    monkeypatch.setattr(
        backup_service_module,
        "SQLiteRestoreManager",
        FailingSwitchManager,
    )
    response = await context["client"].post(
        f"/api/v1/backups/{backup_id}/restore",
        headers=context["headers"],
    )

    assert response.status_code == 503
    with sqlite3.connect(context["live_db"]) as connection:
        missing = connection.execute(
            "SELECT content FROM questions WHERE id = 1"
        ).fetchone()
    assert missing is None
    assert context["image_path"].read_bytes() == context["original_image"]
