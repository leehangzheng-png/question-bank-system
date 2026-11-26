"""DATA-03 whole-file backup identity and no-clobber publication tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.services.backup_integrity import (
    BackupIntegrityError,
    BackupIntegrityMetadata,
    hash_file,
    publish_no_replace,
    read_metadata,
    replace_metadata,
    write_metadata_new,
)


DATA_SHA256 = "3a6eb0790f39ac87c94f3856b2dd2c5d110e6811602261a9a923d3bb23adc8b7"


def test_publish_no_replace_preserves_existing_file(tmp_path: Path) -> None:
    """Replacing os.link with os.replace would overwrite the recovery point."""

    target = tmp_path / "backup.qbbackup"
    temporary = tmp_path / ".backup.tmp"
    target.write_bytes(b"old")
    temporary.write_bytes(b"new")

    with pytest.raises(FileExistsError):
        publish_no_replace(temporary, target)

    assert target.read_bytes() == b"old"
    assert temporary.read_bytes() == b"new"


def test_publish_no_replace_installs_new_file_once(tmp_path: Path) -> None:
    """The exclusively staged bytes become the final archive without a temp."""

    target = tmp_path / "backup.qbbackup"
    temporary = tmp_path / ".backup.tmp"
    temporary.write_bytes(b"new")

    publish_no_replace(temporary, target)

    assert target.read_bytes() == b"new"
    assert not temporary.exists()


def test_sidecar_round_trip_records_exact_backup_identity(tmp_path: Path) -> None:
    """Dropping a digest or changing the filename would break persisted identity."""

    backup = tmp_path / "backup.qbbackup"
    backup.write_bytes(b"data")
    metadata = BackupIntegrityMetadata.for_created_package(
        backup, sha256=DATA_SHA256, note="first"
    )

    sidecar = write_metadata_new(backup, metadata)

    assert sidecar.name == "backup.qbbackup.meta.json"
    assert metadata.sha256 == DATA_SHA256
    assert metadata.filename == "backup.qbbackup"
    assert metadata.size_bytes == 4
    assert metadata.verification_state == "verified"
    assert read_metadata(backup) == metadata


def test_sidecar_creation_does_not_replace_existing_metadata(tmp_path: Path) -> None:
    """A second writer must not silently change the archived checksum."""

    backup = tmp_path / "backup.qbbackup"
    backup.write_bytes(b"data")
    original = BackupIntegrityMetadata.for_created_package(
        backup, sha256=DATA_SHA256, note="first"
    )
    write_metadata_new(backup, original)

    with pytest.raises(FileExistsError):
        write_metadata_new(backup, replace(original, note="second"))

    assert read_metadata(backup) == original


def test_sidecar_rejects_unknown_fields(tmp_path: Path) -> None:
    """A malformed sidecar cannot silently acquire a trusted state."""

    backup = tmp_path / "backup.qbbackup"
    backup.write_bytes(b"data")
    sidecar = tmp_path / "backup.qbbackup.meta.json"
    sidecar.write_text('{"format_version":1,"unexpected":"x"}', encoding="utf-8")

    with pytest.raises(BackupIntegrityError):
        read_metadata(backup)


def test_sidecar_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    """A duplicate key must not let two readers disagree on the checksum."""

    backup = tmp_path / "backup.qbbackup"
    backup.write_bytes(b"data")
    metadata = BackupIntegrityMetadata.for_created_package(
        backup, sha256=DATA_SHA256, note="first"
    )
    sidecar = write_metadata_new(backup, metadata)
    raw = sidecar.read_text(encoding="utf-8")
    sidecar.write_text(
        raw.replace('"format_version":1', '"format_version":1,"format_version":1'),
        encoding="utf-8",
    )

    with pytest.raises(BackupIntegrityError, match="duplicate"):
        read_metadata(backup)


def test_replace_metadata_updates_one_existing_sidecar(tmp_path: Path) -> None:
    """An explicit verification can atomically change the last-check state."""

    backup = tmp_path / "backup.qbbackup"
    backup.write_bytes(b"data")
    initial = BackupIntegrityMetadata.for_created_package(
        backup, sha256=DATA_SHA256, note="first"
    )
    write_metadata_new(backup, initial)
    changed = replace(initial, verification_state="corrupt")

    replace_metadata(backup, changed)

    assert read_metadata(backup) == changed
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "backup.qbbackup",
        "backup.qbbackup.meta.json",
    ]


def test_hash_file_detects_same_size_tampering(tmp_path: Path) -> None:
    """Replacing content without changing size must alter the stored identity."""

    backup = tmp_path / "backup.qbbackup"
    backup.write_bytes(b"data")
    assert hash_file(backup) == DATA_SHA256

    backup.write_bytes(b"date")
    assert hash_file(backup) != DATA_SHA256
