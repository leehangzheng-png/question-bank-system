"""SQLite 完整备份包服务的隔离集成测试。"""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import os
import re
import sqlite3
import subprocess
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.services.backup_service as backup_service_module
from app.config import settings
from app.database import Base
from app.exceptions import ConflictError
from app.models.backup import Backup
from app.services.backup_package import (
    BackupPackageLimitError,
    BackupPackageManager,
    BackupPackageOperationError,
    BackupPackageValidationError,
    PackageLimits,
)
from app.services.backup_integrity import (
    BackupIntegrityMetadata,
    hash_file,
    metadata_path,
    read_metadata,
    write_metadata_new,
)
from app.services.backup_service import BackupService
from app.services.maintenance_service import maintenance_coordinator
from app.services.sqlite_restore import resolve_alembic_head


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def package_limits() -> PackageLimits:
    mib = 1024 * 1024
    return PackageLimits(
        max_archive_bytes=settings.BACKUP_PACKAGE_MAX_ARCHIVE_MB * mib,
        max_unpacked_bytes=settings.BACKUP_PACKAGE_MAX_UNPACKED_MB * mib,
        max_asset_bytes=settings.BACKUP_PACKAGE_MAX_ASSET_MB * mib,
        max_entries=settings.BACKUP_PACKAGE_MAX_ENTRIES,
        max_manifest_bytes=settings.BACKUP_PACKAGE_MAX_MANIFEST_MB * mib,
    )


def write_asset(upload_root: Path, relative_path: str) -> Path:
    path = upload_root / Path(relative_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG_1X1)
    return path


async def replace_questions(
    maker: async_sessionmaker[AsyncSession],
    image_values: list[object],
) -> None:
    async with maker() as session:
        await session.execute(text("DELETE FROM questions"))
        for index, images in enumerate(image_values, start=1):
            await session.execute(
                text(
                    "INSERT INTO questions "
                    "(id, type, subject_id, difficulty, content, options, answer, "
                    "explanation, images, content_hash, created_at, updated_at) "
                    "VALUES (:id, 1, 1, 3, :content, '[]', '\"A\"', NULL, "
                    ":images, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {
                    "id": index,
                    "content": f"question-{index}",
                    "images": None if images is None else json.dumps(images),
                },
            )
        await session.commit()


async def backup_count(maker: async_sessionmaker[AsyncSession]) -> int:
    async with maker() as session:
        return int(await session.scalar(select(func.count(Backup.id))) or 0)


def test_legacy_names_are_unique_under_frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Second-resolution naming would make all 100 names collide."""

    class FrozenDatetime:
        @staticmethod
        def now(tz=None):
            return datetime(2026, 9, 23, 12, 34, 56, tzinfo=timezone.utc)

    monkeypatch.setattr(backup_service_module, "datetime", FrozenDatetime)
    service = BackupService()
    names = [service._generate_filename() for _ in range(100)]

    assert len(set(names)) == 100
    assert all(re.fullmatch(r"question_bank_\d{8}_\d{12}_[0-9a-f]{32}\.sql\.gz", name) for name in names)


@pytest.mark.asyncio
async def test_mysql_writer_does_not_overwrite_existing_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing exclusive gzip mode back to overwrite would destroy old bytes."""

    destination = tmp_path / "existing.sql.gz.tmp"
    destination.write_bytes(b"keep")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=0, stdout="SELECT 1;", stderr=""
        ),
    )

    with pytest.raises(FileExistsError):
        await BackupService()._backup_mysql(destination)

    assert destination.read_bytes() == b"keep"


@pytest.mark.asyncio
async def test_100_concurrent_mysql_creates_keep_distinct_files(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All create calls must leave distinct restorable file identities."""

    context = package_service_context
    monkeypatch.setattr(settings, "DB_TYPE", "mysql")
    monkeypatch.setattr(settings, "MAX_BACKUP_COUNT", 100)

    async def fake_dump(destination: Path) -> None:
        destination.write_bytes(b"\x1f\x8btest")

    monkeypatch.setattr(context["service"], "_backup_mysql", fake_dump)
    rows = await asyncio.gather(
        *(context["service"].create(note=str(index)) for index in range(100))
    )

    assert len({row.path for row in rows}) == 100
    assert all(Path(row.path).is_file() for row in rows)
    assert all(
        (metadata := read_metadata(Path(row.path))) is not None
        and metadata.sha256 == hash_file(Path(row.path))
        and metadata.verification_state == "checksum_recorded"
        for row in rows
    )


@pytest.mark.asyncio
async def test_created_sqlite_package_records_whole_file_checksum(
    package_service_context,
) -> None:
    """Removing sidecar publication would leave no durable file identity."""

    record = await package_service_context["service"].create(note="identity")
    package = Path(record.path)
    metadata = read_metadata(package)

    assert metadata is not None
    assert metadata.filename == package.name
    assert metadata.sha256 == hash_file(package)
    assert metadata.verification_state == "verified"
    assert metadata.note == "identity"


@pytest.mark.asyncio
async def test_record_failure_removes_only_owned_file_and_sidecar(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An uncommitted backup must not leave a published recovery point."""

    context = package_service_context
    service = context["service"]
    existing = context["backup_root"] / "keep.qbbackup"
    existing.write_bytes(b"old")
    sidecar_seen = False

    async def fail_record(destination: Path, note: str) -> Backup:
        nonlocal sidecar_seen
        sidecar_seen = read_metadata(destination) is not None
        raise RuntimeError("row commit failed")

    monkeypatch.setattr(service, "_create_record", fail_record)
    with pytest.raises(RuntimeError, match="row commit failed"):
        await service.create(note="new")

    assert sidecar_seen is True
    assert existing.read_bytes() == b"old"
    assert sorted(path.name for path in context["backup_root"].iterdir()) == [
        "keep.qbbackup"
    ]


@pytest.mark.asyncio
async def test_record_commit_then_error_keeps_referenced_package(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A post-commit error must not delete the row's only recovery file."""

    context = package_service_context
    service = context["service"]

    async def commit_then_raise(destination: Path, note: str) -> Backup:
        async with context["maker"]() as session:
            session.add(Backup(path=str(destination), size_kb=1, note=note))
            await session.commit()
        raise RuntimeError("post-commit refresh failed")

    monkeypatch.setattr(service, "_create_record", commit_then_raise)
    with pytest.raises(RuntimeError, match="post-commit refresh failed"):
        await service.create(note="preserve")

    async with context["maker"]() as session:
        row = await session.scalar(select(Backup).where(Backup.note == "preserve"))
    assert row is not None
    assert Path(row.path).is_file()
    assert metadata_path(Path(row.path)).is_file()


@pytest.mark.asyncio
async def test_mysql_hash_failure_removes_just_published_orphan(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A post-publication hash failure must not leave an untracked archive."""

    context = package_service_context
    monkeypatch.setattr(settings, "DB_TYPE", "mysql")

    async def fake_dump(destination: Path) -> None:
        destination.write_bytes(b"\x1f\x8btest")

    def fail_hash(destination: Path) -> str:
        raise OSError("hash failed")

    monkeypatch.setattr(context["service"], "_backup_mysql", fake_dump)
    monkeypatch.setattr(backup_service_module, "hash_file", fail_hash)

    with pytest.raises(OSError, match="hash failed"):
        await context["service"].create()

    assert await backup_count(context["maker"]) == 0
    assert list(context["backup_root"].iterdir()) == []


@pytest_asyncio.fixture
async def package_service_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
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
    monkeypatch.setattr(settings, "SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS", 1.0)

    # This SQLite catalog also stands in for MySQL in the 100-writer naming
    # test. Coverage overhead must not turn its default 5s lock wait into a
    # spurious MySQL concurrency failure; all 100 publication assertions remain.
    engine = create_async_engine(f"sqlite+aiosqlite:///{live_db}", connect_args={"timeout": 30})
    maker = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    revision = resolve_alembic_head(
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
            {"revision": revision},
        )
        await connection.execute(
            text(
                "INSERT INTO subjects (id, name, parent_id, sort, created_at) "
                "VALUES (1, 'Math', NULL, 0, CURRENT_TIMESTAMP)"
            )
        )

    monkeypatch.setattr(backup_service_module, "async_session_factory", maker)
    monkeypatch.setattr(backup_service_module, "engine", engine)
    service = BackupService()

    yield {
        "service": service,
        "maker": maker,
        "engine": engine,
        "live_db": live_db,
        "backup_root": backup_root,
        "upload_root": upload_root,
        "revision": revision,
    }

    await engine.dispose()


@pytest.mark.asyncio
async def test_same_size_tamper_blocks_restore_before_maintenance(
    package_service_context,
) -> None:
    context = package_service_context
    record = await context["service"].create(note="original")
    path = Path(record.path)
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    assert path.stat().st_size == len(original)

    with pytest.raises(BackupPackageValidationError, match="checksum"):
        await context["service"].restore(record.id)

    assert not maintenance_coordinator.is_maintenance
    assert not list(context["backup_root"].glob("pre-restore/*"))


@pytest.mark.asyncio
async def test_verify_records_corruption_for_same_size_tamper(
    package_service_context,
) -> None:
    context = package_service_context
    record = await context["service"].create(note="check")
    path = Path(record.path)
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))

    result = await context["service"].verify(record.id)

    assert result.verification_state == "corrupt"
    assert result.sha256 != hash_file(path)
    assert read_metadata(path).verification_state == "corrupt"


@pytest.mark.asyncio
async def test_verify_legacy_gzip_records_checksum_and_rejects_invalid_stream(
    package_service_context,
) -> None:
    context = package_service_context
    valid = context["backup_root"] / "legacy.sql.gz"
    with gzip.open(valid, "wb") as stream:
        stream.write(b"SELECT 1;")
    broken = context["backup_root"] / "broken.sql.gz"
    broken.write_bytes(b"\x1f\x8bnot-a-gzip")
    async with context["maker"]() as session:
        first = Backup(path=str(valid), size_kb=1)
        second = Backup(path=str(broken), size_kb=1)
        session.add_all([first, second])
        await session.commit()

    verified = await context["service"].verify(first.id)
    corrupt = await context["service"].verify(second.id)

    assert verified.verification_state == "verified"
    assert verified.sha256 == hash_file(valid)
    assert corrupt.verification_state == "corrupt"
    assert read_metadata(broken).verification_state == "corrupt"


@pytest.mark.asyncio
async def test_reconcile_readds_sidecar_file_missing_from_restored_catalog(
    package_service_context,
) -> None:
    context = package_service_context
    record = await context["service"].create(note="after snapshot")
    path = Path(record.path)
    async with context["maker"]() as session:
        await session.execute(delete(Backup).where(Backup.id == record.id))
        await session.commit()

    assert await context["service"].reconcile() == 1
    rows = await context["service"].list_all()
    assert [Path(row.path).name for row in rows] == [path.name]
    assert rows[0].note == "after snapshot"
    assert await context["service"].reconcile() == 0


@pytest.mark.asyncio
async def test_reconcile_skips_unsafe_and_duplicate_sidecars(
    package_service_context,
) -> None:
    context = package_service_context
    root = context["backup_root"]
    good = root / "already.sql.gz"
    good.write_bytes(b"\x1f\x8btest")
    write_metadata_new(
        good,
        BackupIntegrityMetadata(
            format_version=1,
            filename=good.name,
            sha256=hash_file(good),
            size_bytes=good.stat().st_size,
            created_at="2026-09-23T00:00:00Z",
            note="known",
            backup_format="legacy_sql_gzip",
            last_verified_at=None,
            verification_state="checksum_recorded",
        ),
    )
    alias_dir = root / "alias"
    alias_dir.mkdir()
    async with context["maker"]() as session:
        session.add(Backup(path=str(alias_dir / ".." / good.name), size_kb=1))
        await session.commit()

    malformed = root / "malformed.sql.gz"
    malformed.write_bytes(b"\x1f\x8bbad")
    metadata_path(malformed).write_text("{bad", encoding="utf-8")
    missing = root / "missing.sql.gz"
    metadata_path(missing).write_bytes(metadata_path(good).read_bytes().replace(good.name.encode(), missing.name.encode()))
    outside = root.parent / "outside.sql.gz"
    outside.write_bytes(b"\x1f\x8boutside")
    async with context["maker"]() as session:
        session.add(Backup(path=str(outside), size_kb=1))
        await session.commit()

    assert await context["service"].reconcile() == 0
    assert not metadata_path(outside).exists()
    assert malformed.read_bytes() == b"\x1f\x8bbad"


@pytest.mark.asyncio
async def test_reconcile_creates_unverified_sidecar_for_safe_legacy_row(
    package_service_context,
) -> None:
    context = package_service_context
    path = context["backup_root"] / "old.sql.gz"
    path.write_bytes(b"\x1f\x8bold")
    async with context["maker"]() as session:
        session.add(Backup(path=str(path), size_kb=1, note="old"))
        await session.commit()

    assert await context["service"].reconcile() == 0
    metadata = read_metadata(path)
    assert metadata is not None
    assert metadata.verification_state == "unverified"
    assert metadata.sha256 is None
    assert metadata.note == "old"


@pytest.mark.asyncio
async def test_reconcile_ignores_malformed_existing_path_and_symlink_candidate(
    package_service_context,
) -> None:
    context = package_service_context
    root = context["backup_root"]
    archive = root / "catalog.sql.gz"
    archive.write_bytes(b"\x1f\x8bcatalog")
    write_metadata_new(
        archive,
        BackupIntegrityMetadata(
            format_version=1,
            filename=archive.name,
            sha256=hash_file(archive),
            size_bytes=archive.stat().st_size,
            created_at="2026-09-23T00:00:00Z",
            note="recover",
            backup_format="legacy_sql_gzip",
            last_verified_at=None,
            verification_state="checksum_recorded",
        ),
    )
    async with context["maker"]() as session:
        session.add(Backup(path="\x00invalid", size_kb=1))
        await session.commit()

    assert await context["service"].reconcile() == 1

    linked = root / "linked.sql.gz"
    try:
        os.symlink(archive, linked)
    except OSError:
        return
    metadata_path(linked).write_bytes(
        metadata_path(archive).read_bytes().replace(archive.name.encode(), linked.name.encode())
    )
    assert await context["service"].reconcile() == 0


@pytest.mark.asyncio
async def test_create_sqlite_package_contains_one_sorted_copy_per_asset(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = package_service_context
    paths = ["q/2/b.png", "q/1/a.png"]
    for path in paths:
        write_asset(context["upload_root"], path)
    await replace_questions(
        context["maker"],
        [None, [paths[0]], [paths[1], paths[0], paths[1]]],
    )
    cleanup_called = False

    async def inspect_cleanup(*args, **kwargs):
        del args, kwargs
        nonlocal cleanup_called
        cleanup_called = True
        assert not maintenance_coordinator.is_maintenance
        assert await backup_count(context["maker"]) == 1
        paths = list(context["backup_root"].glob("*.qbbackup"))
        assert len(paths) == 1
        assert read_metadata(paths[0]) is not None
        return 0

    monkeypatch.setattr(context["service"], "cleanup_old", inspect_cleanup)
    real_manager = BackupPackageManager

    class InspectingManager(real_manager):
        async def create(self, **kwargs):
            assert maintenance_coordinator.is_maintenance
            assert kwargs["asset_paths"] == sorted(set(paths))
            with gzip.open(kwargs["database_dump"], "rt", encoding="utf-8") as stream:
                sql = stream.read()
            with closing(sqlite3.connect(":memory:")) as candidate:
                candidate.executescript(sql)
                stored = candidate.execute(
                    "SELECT images FROM questions ORDER BY id"
                ).fetchall()
            referenced = {
                path
                for (raw_images,) in stored
                if raw_images is not None
                for path in json.loads(raw_images)
            }
            assert referenced == set(kwargs["asset_paths"])
            return await super().create(**kwargs)

    monkeypatch.setattr(backup_service_module, "BackupPackageManager", InspectingManager)

    record = await context["service"].create(note="complete package")

    package_path = Path(record.path)
    assert package_path.parent == context["backup_root"]
    assert re.fullmatch(
        r"question_bank_\d{8}_\d{12}_[0-9a-f]{32}\.qbbackup",
        package_path.name,
    )
    assert cleanup_called is True
    assert await backup_count(context["maker"]) == 1
    assert not list(context["backup_root"].glob(".*.tmp"))

    manager = BackupPackageManager(package_limits())
    prepared = manager.prepare_sync(package_path)
    try:
        assert [entry.path for entry in prepared.manifest.assets] == sorted(paths)
        assert prepared.manifest.database.alembic_revision == context["revision"]
    finally:
        manager.discard_sync(prepared)


@pytest.mark.asyncio
async def test_deleting_one_of_two_rows_preserves_shared_file(
    package_service_context,
) -> None:
    """Removing one historical duplicate must not break its surviving row."""

    context = package_service_context
    path = context["backup_root"] / "shared.sql.gz"
    path.write_bytes(b"\x1f\x8bshared")
    async with context["maker"]() as session:
        first = Backup(path=str(path), size_kb=1)
        second = Backup(path=str(path), size_kb=1)
        session.add_all([first, second])
        await session.commit()

    await context["service"].delete(first.id)

    assert path.is_file()
    assert await context["service"].get_by_id(second.id) is not None


@pytest.mark.asyncio
async def test_deleting_row_preserves_file_referenced_by_alias_path(
    package_service_context,
) -> None:
    """A differently spelled path must count as the same physical reference."""

    context = package_service_context
    path = context["backup_root"] / "shared.sql.gz"
    path.write_bytes(b"\x1f\x8bshared")
    # 平台无关的"另一种拼法"：Windows 是 \.\，POSIX 是 /./，两边都会被 resolve 归一化。
    alias = os.path.join(str(context["backup_root"]), ".", "shared.sql.gz")
    async with context["maker"]() as session:
        first = Backup(path=str(path), size_kb=1)
        second = Backup(path=alias, size_kb=1)
        session.add_all([first, second])
        await session.commit()

    await context["service"].delete(first.id)

    assert path.is_file()
    assert await context["service"].get_by_id(second.id) is not None


@pytest.mark.asyncio
async def test_delete_never_unlinks_path_outside_backup_root(
    package_service_context,
) -> None:
    """A path planted in the old database cannot delete unrelated data."""

    context = package_service_context
    outside = context["backup_root"].parent / "outside.sql.gz"
    outside.write_bytes(b"keep")
    async with context["maker"]() as session:
        row = Backup(path=str(outside), size_kb=1)
        session.add(row)
        await session.commit()

    await context["service"].delete(row.id)

    assert outside.read_bytes() == b"keep"


@pytest.mark.asyncio
async def test_delete_does_not_unlink_symlink_backup_entry(
    package_service_context,
) -> None:
    """Even an in-root symlink is not an owned backup file."""

    context = package_service_context
    outside = context["backup_root"].parent / "outside.sql.gz"
    outside.write_bytes(b"\x1f\x8bkeep")
    link = context["backup_root"] / "linked.sql.gz"
    try:
        os.symlink(outside, link)
    except OSError as exc:
        pytest.skip(f"当前测试账户无法创建符号链接: {exc}")
    async with context["maker"]() as session:
        row = Backup(path=str(link), size_kb=1)
        session.add(row)
        await session.commit()

    await context["service"].delete(row.id)

    assert link.is_symlink()
    assert outside.read_bytes() == b"\x1f\x8bkeep"


@pytest.mark.asyncio
async def test_deleting_last_reference_removes_its_sidecar(
    package_service_context,
) -> None:
    """Manual deletion must clean both archive and independent metadata."""

    context = package_service_context
    record = await context["service"].create()
    path = Path(record.path)
    sidecar = metadata_path(path)
    assert path.is_file() and sidecar.is_file()

    await context["service"].delete(record.id)

    assert not path.exists()
    assert not sidecar.exists()


@pytest.mark.asyncio
async def test_retention_keeps_newest_n_with_tied_timestamps(
    package_service_context,
) -> None:
    """Missing the id tie-breaker would retain the wrong recovery points."""

    context = package_service_context
    records: list[Backup] = []
    async with context["maker"]() as session:
        for index in range(12):
            path = context["backup_root"] / f"b{index}.sql.gz"
            path.write_bytes(b"\x1f\x8b" + bytes([index]))
            row = Backup(
                path=str(path),
                size_kb=1,
                created_at=datetime(2026, 9, 23),
            )
            session.add(row)
            records.append(row)
        await session.commit()

    deleted = await context["service"].cleanup_old(keep=3)
    kept = await context["service"].list_all()

    assert deleted == 9
    assert [row.id for row in kept] == [row.id for row in records[-3:]][::-1]
    assert all(Path(row.path).is_file() for row in kept)


@pytest.mark.asyncio
async def test_missing_row_does_not_consume_a_retention_slot(
    package_service_context,
) -> None:
    """A broken record must not evict the only usable older backup."""

    context = package_service_context
    older = await context["service"].create(note="older")
    newest = await context["service"].create(note="newest")
    async with context["maker"]() as session:
        missing = Backup(
            path=str(context["backup_root"] / "missing.qbbackup"),
            size_kb=1,
            created_at=datetime(2100, 1, 1),
        )
        session.add(missing)
        await session.commit()

    await context["service"].cleanup_old(keep=1)

    assert Path(newest.path).is_file()
    assert not Path(older.path).exists()
    assert await context["service"].get_by_id(missing.id) is not None


@pytest.mark.asyncio
async def test_every_create_path_applies_retention_after_success(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual backup creation must enforce the same N-file cap as imports."""

    context = package_service_context
    monkeypatch.setattr(settings, "MAX_BACKUP_COUNT", 2)
    first = await context["service"].create(note="first")
    second = await context["service"].create(note="second")
    third = await context["service"].create(note="third")

    rows = await context["service"].list_all()
    assert [row.id for row in rows] == [third.id, second.id]
    assert not Path(first.path).exists()
    assert not metadata_path(Path(first.path)).exists()
    assert all(Path(row.path).is_file() for row in rows)
    assert all(read_metadata(Path(row.path)) is not None for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_kind",
    ["missing", "malformed", "unsafe", "symlink", "non_file"],
)
async def test_create_rejects_invalid_asset_references_without_artifacts(
    package_service_context,
    failure_kind: str,
) -> None:
    context = package_service_context
    relative_path = "q/1/image.png"
    if failure_kind == "missing":
        images: object = [relative_path]
    elif failure_kind == "malformed":
        images = {"path": relative_path}
    elif failure_kind == "unsafe":
        images = ["../outside.png"]
    elif failure_kind == "non_file":
        (context["upload_root"] / relative_path).mkdir(parents=True)
        images = [relative_path]
    else:
        outside = context["upload_root"].parent / "outside.png"
        outside.write_bytes(PNG_1X1)
        link = context["upload_root"] / Path(relative_path)
        link.parent.mkdir(parents=True)
        try:
            os.symlink(outside, link)
        except OSError as exc:
            pytest.skip(f"当前测试账户无法创建符号链接: {exc}")
        images = [relative_path]
    await replace_questions(context["maker"], [images])

    with pytest.raises(BackupPackageValidationError):
        await context["service"].create()

    assert await backup_count(context["maker"]) == 0
    assert list(context["backup_root"].iterdir()) == []


@pytest.mark.asyncio
async def test_create_rejects_invalid_images_json_without_artifacts(
    package_service_context,
) -> None:
    context = package_service_context
    await replace_questions(context["maker"], [[]])
    with sqlite3.connect(context["live_db"]) as connection:
        connection.execute("UPDATE questions SET images = '{invalid json'")

    with pytest.raises(BackupPackageValidationError):
        await context["service"].create()

    assert await backup_count(context["maker"]) == 0
    assert list(context["backup_root"].iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_type"),
    [
        (BackupPackageValidationError("validation"), BackupPackageValidationError),
        (BackupPackageLimitError("limit"), BackupPackageLimitError),
        (BackupPackageOperationError("publish"), BackupPackageOperationError),
    ],
)
async def test_create_cleans_dump_when_package_creation_fails(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    expected_type: type[Exception],
) -> None:
    context = package_service_context
    await replace_questions(context["maker"], [None])

    class FailingManager:
        def __init__(self, limits: PackageLimits) -> None:
            assert limits.max_entries > 0

        async def create(self, **kwargs):
            del kwargs
            raise failure

    monkeypatch.setattr(backup_service_module, "BackupPackageManager", FailingManager)

    with pytest.raises(expected_type):
        await context["service"].create()

    assert await backup_count(context["maker"]) == 0
    assert list(context["backup_root"].iterdir()) == []


@pytest.mark.asyncio
async def test_create_cleans_partial_dump_when_dump_fails(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = package_service_context

    async def fail_dump(destination: Path) -> None:
        destination.write_bytes(b"partial")
        raise OSError("simulated dump failure")

    monkeypatch.setattr(context["service"], "_backup_sqlite", fail_dump)

    with pytest.raises(OSError, match="simulated"):
        await context["service"].create()

    assert await backup_count(context["maker"]) == 0
    assert list(context["backup_root"].iterdir()) == []


@pytest.mark.asyncio
async def test_create_removes_published_package_when_record_commit_fails(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = package_service_context
    await replace_questions(context["maker"], [None])
    real_maker = context["maker"]
    factory_calls = 0

    class SessionContext:
        def __init__(self) -> None:
            self.session: AsyncSession | None = None

        async def __aenter__(self) -> AsyncSession:
            nonlocal factory_calls
            factory_calls += 1
            self.session = real_maker()
            if factory_calls == 2:
                async def fail_commit() -> None:
                    raise RuntimeError("simulated row commit failure")

                self.session.commit = fail_commit  # type: ignore[method-assign]
            return self.session

        async def __aexit__(self, exc_type, exc, traceback) -> None:
            assert self.session is not None
            await self.session.close()

    monkeypatch.setattr(backup_service_module, "async_session_factory", SessionContext)

    with pytest.raises(RuntimeError, match="row commit failure"):
        await context["service"].create()

    assert await backup_count(real_maker) == 0
    assert list(context["backup_root"].iterdir()) == []


@pytest.mark.asyncio
async def test_create_rejects_multi_worker_sqlite_deployment(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = package_service_context
    monkeypatch.setattr(settings, "APP_WORKER_COUNT", 2)

    with pytest.raises(ConflictError, match="worker"):
        await context["service"].create()

    assert list(context["backup_root"].iterdir()) == []


@pytest.mark.asyncio
async def test_create_cancellation_waits_for_packager_and_removes_orphan(
    package_service_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = package_service_context
    await replace_questions(context["maker"], [None])
    started = threading.Event()
    allow_publish = threading.Event()
    finished = threading.Event()

    class SlowManager:
        def __init__(self, limits: PackageLimits) -> None:
            assert limits.max_entries > 0

        async def create(self, **kwargs):
            def publish():
                started.set()
                if not allow_publish.wait(timeout=5):
                    raise TimeoutError("test did not release package publication")
                kwargs["destination"].write_bytes(b"PK\x03\x04published")
                finished.set()
                return SimpleNamespace(
                    path=kwargs["destination"],
                    sha256="0" * 64,
                    asset_count=0,
                    asset_bytes=0,
                )

            return await asyncio.to_thread(publish)

    monkeypatch.setattr(backup_service_module, "BackupPackageManager", SlowManager)
    task = asyncio.create_task(context["service"].create())
    assert await asyncio.to_thread(started.wait, 2)
    task.cancel()
    await asyncio.sleep(0)
    try:
        assert not task.done()
    finally:
        allow_publish.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(finished.wait, 2)
    assert await backup_count(context["maker"]) == 0
    assert list(context["backup_root"].iterdir()) == []
    assert not maintenance_coordinator.is_maintenance
