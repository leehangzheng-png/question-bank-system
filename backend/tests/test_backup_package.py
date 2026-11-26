"""版本化备份包格式与安全边界测试。"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import stat
import zipfile
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

import app.services.backup_package as backup_package_module
from app.config import Settings
from app.services.backup_package import (
    AssetInstallResult,
    AssetManifestEntry,
    BackupPackageLimitError,
    BackupPackageManifest,
    BackupPackageManager,
    BackupPackageOperationError,
    BackupPackageValidationError,
    DatabaseManifestEntry,
    PackageLimits,
    PreparedBackupPackage,
    parse_manifest,
    validate_asset_path,
)


SHA_A = "a" * 64
SHA_B = "b" * 64


def manifest_dict() -> dict[str, object]:
    return {
        "format": "question-bank-backup",
        "format_version": 1,
        "created_at": "2026-09-22T00:00:00Z",
        "app_version": "1.0.0",
        "database": {
            "type": "sqlite",
            "path": "database.sql.gz",
            "sha256": SHA_A,
            "size_bytes": 123,
            "alembic_revision": "head123",
        },
        "assets": [
            {
                "path": "q/1/a.png",
                "archive_path": "assets/q/1/a.png",
                "sha256": SHA_B,
                "size_bytes": 45,
            },
            {
                "path": "q/2/题目.png",
                "archive_path": "assets/q/2/题目.png",
                "sha256": SHA_A,
                "size_bytes": 67,
            },
        ],
    }


def manifest_bytes(value: dict[str, object] | None = None) -> bytes:
    return json.dumps(
        value or manifest_dict(),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def generous_limits(**overrides: int) -> PackageLimits:
    values = {
        "max_archive_bytes": 10_000,
        "max_unpacked_bytes": 10_000,
        "max_asset_bytes": 1_000,
        "max_entries": 100,
        "max_manifest_bytes": 10_000,
    }
    values.update(overrides)
    return PackageLimits(**values)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("q/1/a.png", "q/1/a.png"),
        ("q/question-1/题目 1.png", "q/question-1/题目 1.png"),
        ("q/001/nested.name.webp", "q/001/nested.name.webp"),
    ],
)
def test_validate_asset_path_accepts_canonical_question_paths(
    value: str,
    expected: str,
) -> None:
    assert validate_asset_path(value).as_posix() == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "/q/x",
        "C:/q/x",
        r"C:\q\x",
        "//server/share",
        r"\\server\share",
        "q/../x",
        "q/./x",
        "q//x",
        "q",
        "other/1/x.png",
        "q/1/\x00x.png",
        "q/1/",
        "./q/1/x.png",
    ],
)
def test_validate_asset_path_rejects_noncanonical_or_escaping_paths(
    value: str,
) -> None:
    with pytest.raises(BackupPackageValidationError):
        validate_asset_path(value)


def test_manifest_round_trip_is_stable_utf8_and_immutable() -> None:
    parsed = parse_manifest(manifest_bytes(), generous_limits())

    assert parsed.assets[0].path == "q/1/a.png"
    assert parsed.assets[1].path == "q/2/题目.png"
    assert parsed.to_json_bytes() == manifest_bytes()
    assert "题目.png".encode() in parsed.to_json_bytes()

    with pytest.raises(FrozenInstanceError):
        parsed.app_version = "changed"  # type: ignore[misc]


def test_manifest_dataclasses_serialize_to_the_strict_wire_shape() -> None:
    value = BackupPackageManifest(
        format="question-bank-backup",
        format_version=1,
        created_at="2026-09-22T00:00:00Z",
        app_version="1.0.0",
        database=DatabaseManifestEntry(
            type="sqlite",
            path="database.sql.gz",
            sha256=SHA_A,
            size_bytes=123,
            alembic_revision="head123",
        ),
        assets=(
            AssetManifestEntry(
                path="q/1/a.png",
                archive_path="assets/q/1/a.png",
                sha256=SHA_B,
                size_bytes=45,
            ),
        ),
    )

    decoded = json.loads(value.to_json_bytes())
    assert decoded["database"]["path"] == "database.sql.gz"
    assert decoded["assets"] == [
        {
            "path": "q/1/a.png",
            "archive_path": "assets/q/1/a.png",
            "sha256": SHA_B,
            "size_bytes": 45,
        }
    ]


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (lambda value: value.pop("format"), "fields"),
        (lambda value: value.update(extra=True), "fields"),
        (lambda value: value.update(format="other"), "format"),
        (lambda value: value.update(format_version=2), "version"),
        (lambda value: value.update(created_at="2026-09-22"), "created_at"),
        (
            lambda value: value["database"].update(type="mysql"),  # type: ignore[union-attr]
            "database type",
        ),
        (
            lambda value: value["database"].update(path="db.sql.gz"),  # type: ignore[union-attr]
            "database path",
        ),
        (
            lambda value: value["database"].update(sha256=SHA_A.upper()),  # type: ignore[union-attr]
            "sha256",
        ),
        (
            lambda value: value["database"].update(size_bytes=-1),  # type: ignore[union-attr]
            "size",
        ),
        (
            lambda value: value["database"].update(size_bytes=True),  # type: ignore[union-attr]
            "size",
        ),
        (
            lambda value: value["database"].update(extra=True),  # type: ignore[union-attr]
            "database fields",
        ),
        (
            lambda value: value["assets"][0].update(  # type: ignore[index,union-attr]
                archive_path="assets/q/2/not-a.png"
            ),
            "archive_path",
        ),
        (
            lambda value: value["assets"][0].update(extra=True),  # type: ignore[index,union-attr]
            "asset fields",
        ),
    ],
)
def test_parse_manifest_rejects_invalid_wire_contract(
    mutator,
    match: str,
) -> None:
    value = copy.deepcopy(manifest_dict())
    mutator(value)

    with pytest.raises(BackupPackageValidationError, match=match):
        parse_manifest(manifest_bytes(value), generous_limits())


def test_parse_manifest_rejects_unsorted_and_duplicate_assets() -> None:
    unsorted = manifest_dict()
    unsorted["assets"] = list(reversed(unsorted["assets"]))  # type: ignore[arg-type]
    with pytest.raises(BackupPackageValidationError, match="sorted"):
        parse_manifest(manifest_bytes(unsorted), generous_limits())

    duplicate = manifest_dict()
    duplicate["assets"].append(copy.deepcopy(duplicate["assets"][0]))  # type: ignore[union-attr,index]
    with pytest.raises(BackupPackageValidationError, match="duplicate"):
        parse_manifest(manifest_bytes(duplicate), generous_limits())


def test_parse_manifest_rejects_duplicate_json_object_keys() -> None:
    raw = manifest_bytes().replace(
        b'"format":',
        b'"format":"shadow","format":',
        1,
    )

    with pytest.raises(BackupPackageValidationError, match="duplicate JSON key"):
        parse_manifest(raw, generous_limits())


def test_parse_manifest_enforces_manifest_byte_limit_at_boundary() -> None:
    raw = manifest_bytes()
    assert parse_manifest(
        raw,
        generous_limits(max_manifest_bytes=len(raw)),
    ).format_version == 1

    with pytest.raises(BackupPackageLimitError, match="manifest"):
        parse_manifest(
            raw,
            generous_limits(max_manifest_bytes=len(raw) - 1),
        )


@pytest.mark.parametrize(
    "field",
    [
        "max_archive_bytes",
        "max_unpacked_bytes",
        "max_asset_bytes",
        "max_entries",
        "max_manifest_bytes",
    ],
)
@pytest.mark.parametrize("value", [0, -1, True])
def test_package_limits_require_positive_non_boolean_integers(
    field: str,
    value: int | bool,
) -> None:
    with pytest.raises(ValueError, match=field):
        generous_limits(**{field: value})  # type: ignore[arg-type]


def test_settings_expose_positive_package_budget_defaults() -> None:
    value = Settings(_env_file=None)
    assert value.BACKUP_PACKAGE_MAX_ARCHIVE_MB == 2048
    assert value.BACKUP_PACKAGE_MAX_UNPACKED_MB == 4096
    assert value.BACKUP_PACKAGE_MAX_ASSET_MB == 50
    assert value.BACKUP_PACKAGE_MAX_ENTRIES == 10_000
    assert value.BACKUP_PACKAGE_MAX_MANIFEST_MB == 16


@pytest.mark.parametrize(
    "field",
    [
        "BACKUP_PACKAGE_MAX_ARCHIVE_MB",
        "BACKUP_PACKAGE_MAX_UNPACKED_MB",
        "BACKUP_PACKAGE_MAX_ASSET_MB",
        "BACKUP_PACKAGE_MAX_ENTRIES",
        "BACKUP_PACKAGE_MAX_MANIFEST_MB",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_settings_reject_nonpositive_package_budgets(
    field: str,
    value: int,
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


def make_package_manager() -> BackupPackageManager:
    return BackupPackageManager(
        generous_limits(
            max_archive_bytes=1_000_000,
            max_unpacked_bytes=1_000_000,
            max_asset_bytes=100_000,
        )
    )


def create_package_inputs(
    tmp_path: Path,
) -> tuple[Path, Path, dict[str, bytes]]:
    database_dump = tmp_path / "source" / "database.sql.gz"
    database_dump.parent.mkdir()
    database_dump.write_bytes(b"stable sqlite dump")
    upload_root = tmp_path / "uploads"
    assets = {
        "q/20/z.png": b"last asset",
        "q/3/a.png": b"first asset",
    }
    for relative, content in assets.items():
        path = upload_root.joinpath(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return database_dump, upload_root, assets


def test_create_sync_publishes_exact_zero_asset_package(tmp_path: Path) -> None:
    database_dump, upload_root, _ = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "empty.qbbackup"
    destination.parent.mkdir()

    published = make_package_manager().create_sync(
        database_dump=database_dump,
        asset_paths=[],
        upload_root=upload_root,
        destination=destination,
        alembic_revision="head123",
        created_at=datetime(2026, 9, 22, tzinfo=UTC),
        app_version="1.0.0",
    )

    assert published.path == destination
    assert published.path.suffix == ".qbbackup"
    assert published.asset_count == 0
    assert published.asset_bytes == 0
    assert published.sha256 == hashlib.sha256(destination.read_bytes()).hexdigest()
    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == ["manifest.json", "database.sql.gz"]
        assert archive.read("database.sql.gz") == b"stable sqlite dump"
        manifest = parse_manifest(
            archive.read("manifest.json"),
            generous_limits(),
        )
    assert manifest.assets == ()
    assert manifest.database.sha256 == hashlib.sha256(
        b"stable sqlite dump"
    ).hexdigest()
    assert manifest.database.size_bytes == len(b"stable sqlite dump")
    assert manifest.database.alembic_revision == "head123"


def test_create_async_publishes_sorted_assets_and_exact_bytes(
    tmp_path: Path,
) -> None:
    database_dump, upload_root, assets = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "full.qbbackup"
    destination.parent.mkdir()

    published = asyncio.run(
        make_package_manager().create(
            database_dump=database_dump,
            asset_paths=["q/20/z.png", "q/3/a.png"],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, 1, 2, 3, 456789, tzinfo=UTC),
            app_version="1.0.0",
        )
    )

    assert [entry.path for entry in published.manifest.assets] == [
        "q/20/z.png",
        "q/3/a.png",
    ]
    assert published.asset_count == 2
    assert published.asset_bytes == sum(map(len, assets.values()))
    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == [
            "manifest.json",
            "database.sql.gz",
            "assets/q/20/z.png",
            "assets/q/3/a.png",
        ]
        for relative, content in assets.items():
            assert archive.read(f"assets/{relative}") == content
        wire_manifest = parse_manifest(
            archive.read("manifest.json"),
            generous_limits(),
        )
    assert wire_manifest == published.manifest
    assert wire_manifest.created_at == "2026-09-22T01:02:03.456789Z"
    for entry in wire_manifest.assets:
        assert entry.sha256 == hashlib.sha256(assets[entry.path]).hexdigest()
        assert entry.size_bytes == len(assets[entry.path])


def assert_no_owned_temporary_package(destination: Path) -> None:
    assert list(destination.parent.glob(f".{destination.name}.*.tmp")) == []


def test_create_rejects_existing_destination_without_overwrite(
    tmp_path: Path,
) -> None:
    database_dump, upload_root, _ = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "existing.qbbackup"
    destination.parent.mkdir()
    destination.write_bytes(b"keep me")

    with pytest.raises(BackupPackageOperationError, match="already exists"):
        make_package_manager().create_sync(
            database_dump=database_dump,
            asset_paths=[],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, tzinfo=UTC),
            app_version="1.0.0",
        )

    assert destination.read_bytes() == b"keep me"
    assert_no_owned_temporary_package(destination)


def test_create_cleans_temporary_package_when_zip_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_dump, upload_root, _ = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "write-fails.qbbackup"
    destination.parent.mkdir()

    def fail_write(*args, **kwargs) -> None:
        raise OSError("injected zip write failure")

    monkeypatch.setattr(zipfile.ZipFile, "write", fail_write)
    with pytest.raises(BackupPackageOperationError):
        make_package_manager().create_sync(
            database_dump=database_dump,
            asset_paths=[],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, tzinfo=UTC),
            app_version="1.0.0",
        )

    assert not destination.exists()
    assert_no_owned_temporary_package(destination)


def test_create_cleans_temporary_package_when_reopen_validation_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_dump, upload_root, _ = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "validation-fails.qbbackup"
    destination.parent.mkdir()

    def fail_validation(*args, **kwargs) -> None:
        raise BackupPackageValidationError("injected self-check failure")

    monkeypatch.setattr(
        backup_package_module,
        "_verify_created_package",
        fail_validation,
    )
    with pytest.raises(BackupPackageValidationError, match="self-check"):
        make_package_manager().create_sync(
            database_dump=database_dump,
            asset_paths=[],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, tzinfo=UTC),
            app_version="1.0.0",
        )

    assert not destination.exists()
    assert_no_owned_temporary_package(destination)


def test_create_cleans_temporary_package_when_atomic_publish_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_dump, upload_root, _ = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "publish-fails.qbbackup"
    destination.parent.mkdir()

    def fail_publish(source: Path, target: Path) -> None:
        raise OSError("injected publication failure")

    monkeypatch.setattr(backup_package_module, "publish_no_replace", fail_publish)
    with pytest.raises(BackupPackageOperationError):
        make_package_manager().create_sync(
            database_dump=database_dump,
            asset_paths=[],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, tzinfo=UTC),
            app_version="1.0.0",
        )

    assert not destination.exists()
    assert_no_owned_temporary_package(destination)


def test_create_does_not_replace_destination_published_during_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Removing the no-clobber final publish would destroy a competing backup."""

    database_dump, upload_root, _ = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "raced.qbbackup"
    destination.parent.mkdir()
    real_publish = backup_package_module.publish_no_replace

    def competing_publish(source: Path, target: Path) -> None:
        target.write_bytes(b"winner")
        real_publish(source, target)

    monkeypatch.setattr(backup_package_module, "publish_no_replace", competing_publish)
    with pytest.raises(BackupPackageOperationError):
        make_package_manager().create_sync(
            database_dump=database_dump,
            asset_paths=[],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, tzinfo=UTC),
            app_version="1.0.0",
        )

    assert destination.read_bytes() == b"winner"
    assert_no_owned_temporary_package(destination)


def test_create_rejects_asset_symlink_without_publishing(tmp_path: Path) -> None:
    database_dump, upload_root, assets = create_package_inputs(tmp_path)
    destination = tmp_path / "backups" / "symlink.qbbackup"
    destination.parent.mkdir()
    source = upload_root / "q" / "3" / "a.png"
    target = tmp_path / "outside.png"
    target.write_bytes(assets["q/3/a.png"])
    source.unlink()
    try:
        source.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")

    with pytest.raises(BackupPackageValidationError, match="symlink"):
        make_package_manager().create_sync(
            database_dump=database_dump,
            asset_paths=["q/3/a.png"],
            upload_root=upload_root,
            destination=destination,
            alembic_revision="head123",
            created_at=datetime(2026, 9, 22, tzinfo=UTC),
            app_version="1.0.0",
        )

    assert not destination.exists()


def make_valid_package(
    tmp_path: Path,
) -> tuple[BackupPackageManager, Path, dict[str, bytes]]:
    manager = make_package_manager()
    database_dump, upload_root, assets = create_package_inputs(tmp_path)
    package_path = tmp_path / "backups" / "valid.qbbackup"
    package_path.parent.mkdir()
    manager.create_sync(
        database_dump=database_dump,
        asset_paths=list(reversed(assets)),
        upload_root=upload_root,
        destination=package_path,
        alembic_revision="head123",
        created_at=datetime(2026, 9, 22, tzinfo=UTC),
        app_version="1.0.0",
    )
    return manager, package_path, assets


def zip_entries(package_path: Path) -> list[tuple[zipfile.ZipInfo, bytes]]:
    with zipfile.ZipFile(package_path) as archive:
        return [
            (info, archive.read(info))
            for info in archive.infolist()
        ]


def rewrite_zip(
    package_path: Path,
    entries: list[tuple[str | zipfile.ZipInfo, bytes]],
) -> None:
    with zipfile.ZipFile(
        package_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        for name_or_info, content in entries:
            archive.writestr(name_or_info, content)


def staging_directories(package_path: Path) -> list[Path]:
    return list(package_path.parent.glob(".qbrestore-*"))


def test_prepare_stages_valid_package_and_discard_removes_only_its_root(
    tmp_path: Path,
) -> None:
    manager, package_path, assets = make_valid_package(tmp_path)

    prepared = manager.prepare_sync(package_path)

    assert isinstance(prepared, PreparedBackupPackage)
    assert prepared.database_dump.read_bytes() == b"stable sqlite dump"
    for relative, content in assets.items():
        assert prepared.asset_root.joinpath(*relative.split("/")).read_bytes() == content
    assert prepared.package_sha256 == hashlib.sha256(
        package_path.read_bytes()
    ).hexdigest()
    unrelated = package_path.parent / ".qbrestore-unrelated"
    unrelated.mkdir()

    asyncio.run(manager.discard(prepared))

    assert not prepared.staging_root.exists()
    assert unrelated.is_dir()


def test_prepare_rejects_duplicate_archive_names_and_cleans_staging(
    tmp_path: Path,
) -> None:
    manager, package_path, _ = make_valid_package(tmp_path)
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(package_path, "a") as archive:
            archive.writestr("database.sql.gz", b"duplicate")

    with pytest.raises(BackupPackageValidationError, match="duplicate"):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


@pytest.mark.parametrize("mutation", ["extra", "missing", "directory", "invalid"])
def test_prepare_rejects_non_manifest_entry_sets(
    tmp_path: Path,
    mutation: str,
) -> None:
    manager, package_path, _ = make_valid_package(tmp_path)
    entries = zip_entries(package_path)
    if mutation == "extra":
        entries.append((zipfile.ZipInfo("extra.bin"), b"extra"))
    elif mutation == "missing":
        entries = [
            (info, content)
            for info, content in entries
            if info.filename != "assets/q/3/a.png"
        ]
    elif mutation == "directory":
        directory = zipfile.ZipInfo("assets/q/3/")
        directory.external_attr = (stat.S_IFDIR | 0o755) << 16
        entries.append((directory, b""))
    else:
        entries.append((zipfile.ZipInfo("../escape"), b"escape"))
    rewrite_zip(package_path, entries)

    with pytest.raises(BackupPackageValidationError):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


def test_prepare_rejects_encrypted_flag_before_extracting(
    tmp_path: Path,
) -> None:
    manager, package_path, _ = make_valid_package(tmp_path)
    raw = bytearray(package_path.read_bytes())
    for signature, flag_offset in (
        (b"PK\x03\x04", 6),
        (b"PK\x01\x02", 8),
    ):
        index = raw.find(signature)
        assert index >= 0
        start = index + flag_offset
        flags = int.from_bytes(raw[start : start + 2], "little") | 1
        raw[start : start + 2] = flags.to_bytes(2, "little")
    package_path.write_bytes(raw)

    with pytest.raises(BackupPackageValidationError, match="encrypted"):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


def test_prepare_rejects_unix_symlink_entry(
    tmp_path: Path,
) -> None:
    manager, package_path, _ = make_valid_package(tmp_path)
    entries = []
    for info, content in zip_entries(package_path):
        if info.filename == "assets/q/3/a.png":
            info = zipfile.ZipInfo(info.filename)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        entries.append((info, content))
    rewrite_zip(package_path, entries)

    with pytest.raises(BackupPackageValidationError, match="regular file"):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


def test_prepare_rejects_corrupt_central_directory(
    tmp_path: Path,
) -> None:
    manager, package_path, _ = make_valid_package(tmp_path)
    package_path.write_bytes(package_path.read_bytes()[:-12])

    with pytest.raises(BackupPackageValidationError, match="ZIP"):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


@pytest.mark.parametrize("mutation", ["hash", "size", "archive_path"])
def test_prepare_rejects_manifest_or_payload_mismatch(
    tmp_path: Path,
    mutation: str,
) -> None:
    manager, package_path, _ = make_valid_package(tmp_path)
    entries = zip_entries(package_path)
    rewritten: list[tuple[str | zipfile.ZipInfo, bytes]] = []
    for info, content in entries:
        if mutation == "hash" and info.filename == "assets/q/3/a.png":
            content = b"tampered bytes"
        if info.filename == "manifest.json" and mutation in {"size", "archive_path"}:
            value = json.loads(content)
            if mutation == "size":
                value["assets"][0]["size_bytes"] += 1
            else:
                value["assets"][0]["archive_path"] = "assets/q/9/other.png"
            content = json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        rewritten.append((info, content))
    rewrite_zip(package_path, rewritten)

    with pytest.raises(BackupPackageValidationError):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


def package_measures(package_path: Path) -> tuple[int, int, int, int, int]:
    with zipfile.ZipFile(package_path) as archive:
        infos = archive.infolist()
        manifest_bytes_count = archive.getinfo("manifest.json").file_size
        asset_bytes_count = archive.getinfo("assets/q/3/a.png").file_size
        total_unpacked = sum(info.file_size for info in infos)
    return (
        package_path.stat().st_size,
        manifest_bytes_count,
        len(infos),
        asset_bytes_count,
        total_unpacked,
    )


@pytest.mark.parametrize(
    ("field", "measure_index"),
    [
        ("max_archive_bytes", 0),
        ("max_manifest_bytes", 1),
        ("max_entries", 2),
        ("max_asset_bytes", 3),
        ("max_unpacked_bytes", 4),
    ],
)
def test_prepare_accepts_budget_exactly_at_boundary(
    tmp_path: Path,
    field: str,
    measure_index: int,
) -> None:
    _, package_path, _ = make_valid_package(tmp_path)
    measures = package_measures(package_path)
    values = {
        "max_archive_bytes": measures[0] + 1_000,
        "max_manifest_bytes": measures[1] + 1_000,
        "max_entries": measures[2] + 10,
        "max_asset_bytes": measures[3] + 1_000,
        "max_unpacked_bytes": measures[4] + 1_000,
    }
    values[field] = measures[measure_index]
    limits = PackageLimits(**values)
    manager = BackupPackageManager(limits)

    prepared = manager.prepare_sync(package_path)

    asyncio.run(manager.discard(prepared))
    assert staging_directories(package_path) == []


@pytest.mark.parametrize(
    ("field", "measure_index"),
    [
        ("max_archive_bytes", 0),
        ("max_manifest_bytes", 1),
        ("max_entries", 2),
        ("max_asset_bytes", 3),
        ("max_unpacked_bytes", 4),
    ],
)
def test_prepare_rejects_budget_one_below_required(
    tmp_path: Path,
    field: str,
    measure_index: int,
) -> None:
    _, package_path, _ = make_valid_package(tmp_path)
    measures = package_measures(package_path)
    values = {
        "max_archive_bytes": measures[0] + 1_000,
        "max_manifest_bytes": measures[1] + 1_000,
        "max_entries": measures[2] + 10,
        "max_asset_bytes": measures[3] + 1_000,
        "max_unpacked_bytes": measures[4] + 1_000,
    }
    values[field] = measures[measure_index] - 1
    limits = PackageLimits(**values)
    manager = BackupPackageManager(limits)

    with pytest.raises(BackupPackageLimitError):
        manager.prepare_sync(package_path)

    assert staging_directories(package_path) == []


def prepare_package_with_assets(
    tmp_path: Path,
    assets: dict[str, bytes],
) -> tuple[BackupPackageManager, PreparedBackupPackage]:
    database_dump = tmp_path / "source" / "database.sql.gz"
    database_dump.parent.mkdir()
    database_dump.write_bytes(b"stable sqlite dump")
    source_root = tmp_path / "source-uploads"
    for relative, content in assets.items():
        source = source_root.joinpath(*relative.split("/"))
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
    manager = make_package_manager()
    package_path = tmp_path / "backups" / "install.qbbackup"
    package_path.parent.mkdir()
    manager.create_sync(
        database_dump=database_dump,
        asset_paths=list(reversed(assets)),
        upload_root=source_root,
        destination=package_path,
        alembic_revision="head123",
        created_at=datetime(2026, 9, 22, tzinfo=UTC),
        app_version="1.0.0",
    )
    return manager, manager.prepare_sync(package_path)


def test_install_assets_adds_all_missing_files(tmp_path: Path) -> None:
    assets = {
        "q/1/a.png": b"alpha",
        "q/2/b.png": b"beta",
    }
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    live_root.mkdir()

    result = asyncio.run(manager.install_assets(prepared, live_root))

    assert result == AssetInstallResult(restored_count=2, reused_count=0)
    for relative, content in assets.items():
        assert live_root.joinpath(*relative.split("/")).read_bytes() == content
    manager.discard_sync(prepared)


def test_install_assets_reuses_all_equal_files(tmp_path: Path) -> None:
    assets = {
        "q/1/a.png": b"alpha",
        "q/2/b.png": b"beta",
    }
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    for relative, content in assets.items():
        target = live_root.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    result = manager.install_assets_sync(prepared, live_root)

    assert result == AssetInstallResult(restored_count=0, reused_count=2)
    for relative, content in assets.items():
        assert live_root.joinpath(*relative.split("/")).read_bytes() == content
    manager.discard_sync(prepared)


@pytest.mark.parametrize(
    "conflict_path",
    ["q/1/a.png", "q/2/b.png", "q/3/c.png"],
)
def test_install_assets_preflights_every_conflict_before_copying(
    tmp_path: Path,
    conflict_path: str,
) -> None:
    assets = {
        "q/1/a.png": b"alpha",
        "q/2/b.png": b"beta",
        "q/3/c.png": b"gamma",
    }
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    conflict = live_root.joinpath(*conflict_path.split("/"))
    conflict.parent.mkdir(parents=True, exist_ok=True)
    conflict.write_bytes(b"different current bytes")

    with pytest.raises(BackupPackageValidationError, match="conflict"):
        manager.install_assets_sync(prepared, live_root)

    assert conflict.read_bytes() == b"different current bytes"
    for relative in assets:
        target = live_root.joinpath(*relative.split("/"))
        if relative != conflict_path:
            assert not target.exists()
    manager.discard_sync(prepared)


def test_install_assets_rejects_destination_symlink(tmp_path: Path) -> None:
    assets = {"q/1/a.png": b"alpha"}
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    target = live_root / "q" / "1" / "a.png"
    target.parent.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"alpha")
    try:
        target.symlink_to(outside)
    except OSError as exc:
        manager.discard_sync(prepared)
        pytest.skip(f"symlink creation unavailable: {exc}")

    with pytest.raises(BackupPackageValidationError, match="symlink"):
        manager.install_assets_sync(prepared, live_root)

    assert outside.read_bytes() == b"alpha"
    manager.discard_sync(prepared)


def test_install_assets_rejects_parent_symlink_escape(tmp_path: Path) -> None:
    assets = {"q/1/a.png": b"alpha"}
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    live_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (live_root / "q").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        manager.discard_sync(prepared)
        pytest.skip(f"directory symlink creation unavailable: {exc}")

    with pytest.raises(BackupPackageValidationError, match="symlink"):
        manager.install_assets_sync(prepared, live_root)

    assert list(outside.iterdir()) == []
    manager.discard_sync(prepared)


def test_install_assets_reuses_equal_target_created_after_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assets = {"q/1/a.png": b"alpha"}
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    live_root.mkdir()
    original = backup_package_module._publish_missing_asset

    def create_equal_target_then_publish(*, source, target, entry, operation_id):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(assets[entry.path])
        return original(
            source=source,
            target=target,
            entry=entry,
            operation_id=operation_id,
        )

    monkeypatch.setattr(
        backup_package_module,
        "_publish_missing_asset",
        create_equal_target_then_publish,
    )

    result = manager.install_assets_sync(prepared, live_root)

    assert result == AssetInstallResult(restored_count=0, reused_count=1)
    assert (live_root / "q" / "1" / "a.png").read_bytes() == b"alpha"
    manager.discard_sync(prepared)


def test_install_assets_copy_failure_keeps_first_additive_file_valid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assets = {
        "q/1/a.png": b"alpha",
        "q/2/b.png": b"beta",
    }
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    live_root.mkdir()
    original = backup_package_module._publish_missing_asset
    call_count = 0

    def fail_second_publish(*, source, target, entry, operation_id):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("injected copy failure")
        return original(
            source=source,
            target=target,
            entry=entry,
            operation_id=operation_id,
        )

    monkeypatch.setattr(
        backup_package_module,
        "_publish_missing_asset",
        fail_second_publish,
    )

    with pytest.raises(BackupPackageOperationError):
        manager.install_assets_sync(prepared, live_root)

    assert (live_root / "q" / "1" / "a.png").read_bytes() == b"alpha"
    assert not (live_root / "q" / "2" / "b.png").exists()
    manager.discard_sync(prepared)


def test_install_assets_rejects_corrupt_temporary_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assets = {"q/1/a.png": b"alpha"}
    manager, prepared = prepare_package_with_assets(tmp_path, assets)
    live_root = tmp_path / "live-uploads"
    live_root.mkdir()

    def write_corrupt_copy(source: Path, temporary: Path) -> None:
        temporary.write_bytes(b"corrupt")

    monkeypatch.setattr(
        backup_package_module,
        "_copy_asset_to_temporary",
        write_corrupt_copy,
        raising=False,
    )

    with pytest.raises(BackupPackageValidationError, match="temporary"):
        manager.install_assets_sync(prepared, live_root)

    assert not (live_root / "q" / "1" / "a.png").exists()
    assert list((live_root / "q" / "1").glob(".*.tmp")) == []
    manager.discard_sync(prepared)
