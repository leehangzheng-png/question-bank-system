"""备份文件的不可覆盖发布与独立完整性元数据。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal


logger = logging.getLogger(__name__)
_MAX_METADATA_BYTES = 16 * 1024
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_BACKUP_FORMATS = frozenset({"package_v1", "legacy_sql_gzip"})
_VERIFICATION_STATES = frozenset(
    {"verified", "checksum_recorded", "unverified", "missing", "corrupt"}
)


class BackupIntegrityError(ValueError):
    """备份完整性元数据缺失必要约束或与文件身份冲突。"""


@dataclass(frozen=True)
class BackupIntegrityMetadata:
    """独立于被备份数据库的最后一次完整性检查记录。"""

    format_version: Literal[1]
    filename: str
    sha256: str | None
    size_bytes: int
    created_at: str
    note: str
    backup_format: Literal["package_v1", "legacy_sql_gzip"]
    last_verified_at: str | None
    verification_state: Literal[
        "verified", "checksum_recorded", "unverified", "missing", "corrupt"
    ]

    @classmethod
    def for_created_package(
        cls,
        backup_file: Path,
        *,
        sha256: str,
        note: str,
    ) -> "BackupIntegrityMetadata":
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        metadata = cls(
            format_version=1,
            filename=backup_file.name,
            sha256=sha256,
            size_bytes=backup_file.stat().st_size,
            created_at=now,
            note=note,
            backup_format="package_v1",
            last_verified_at=now,
            verification_state="verified",
        )
        _validate_metadata(metadata, backup_file)
        return metadata


def metadata_path(backup_file: Path) -> Path:
    """返回与备份文件同目录、同身份的 sidecar 路径。"""

    return backup_file.with_name(f"{backup_file.name}.meta.json")


def publish_no_replace(temporary: Path, destination: Path) -> None:
    """原子创建最终路径；目标已存在时保留其原有内容。"""

    os.link(temporary, destination)
    try:
        temporary.unlink()
    except OSError:
        logger.warning(
            "已发布备份但暂存文件未能删除: filename=%s", temporary.name,
            exc_info=True,
        )


def hash_file(path: Path) -> str:
    """流式计算备份文件 SHA-256，不读取整包到内存。"""

    if path.is_symlink():
        raise BackupIntegrityError("backup file cannot be a symlink")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_metadata_new(
    backup_file: Path,
    metadata: BackupIntegrityMetadata,
) -> Path:
    """排他发布新 sidecar，绝不覆盖已有校验身份。"""

    _validate_metadata(metadata, backup_file)
    sidecar = metadata_path(backup_file)
    temporary = _write_temporary(sidecar, metadata)
    try:
        publish_no_replace(temporary, sidecar)
    finally:
        temporary.unlink(missing_ok=True)
    return sidecar


def replace_metadata(
    backup_file: Path,
    metadata: BackupIntegrityMetadata,
) -> None:
    """仅在显式复检后原子替换已有 sidecar。"""

    _validate_metadata(metadata, backup_file)
    if read_metadata(backup_file) is None:
        raise BackupIntegrityError("backup metadata does not exist")
    sidecar = metadata_path(backup_file)
    temporary = _write_temporary(sidecar, metadata)
    try:
        os.replace(temporary, sidecar)
    finally:
        temporary.unlink(missing_ok=True)


def read_metadata(backup_file: Path) -> BackupIntegrityMetadata | None:
    """严格读取 sidecar；不存在返回 None，非法内容绝不降级为可信。"""

    sidecar = metadata_path(backup_file)
    if sidecar.is_symlink():
        raise BackupIntegrityError("backup metadata cannot be a symlink")
    try:
        with sidecar.open("rb") as stream:
            raw = stream.read(_MAX_METADATA_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BackupIntegrityError("backup metadata cannot be read") from exc
    if len(raw) > _MAX_METADATA_BYTES:
        raise BackupIntegrityError("backup metadata exceeds size limit")
    try:
        parsed = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_json_object
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupIntegrityError("backup metadata is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise BackupIntegrityError("backup metadata must be an object")
    expected = {field.name for field in fields(BackupIntegrityMetadata)}
    if set(parsed) != expected:
        raise BackupIntegrityError("backup metadata fields do not match version 1")
    metadata = BackupIntegrityMetadata(**parsed)
    _validate_metadata(metadata, backup_file)
    return metadata


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise BackupIntegrityError("duplicate backup metadata key")
        result[key] = value
    return result


def _write_temporary(
    sidecar: Path,
    metadata: BackupIntegrityMetadata,
) -> Path:
    payload = json.dumps(
        asdict(metadata), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(payload) > _MAX_METADATA_BYTES:
        raise BackupIntegrityError("backup metadata exceeds size limit")
    temporary = sidecar.with_name(f".{sidecar.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _validate_timestamp(value: object, *, nullable: bool) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str):
        raise BackupIntegrityError("invalid backup metadata timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BackupIntegrityError("invalid backup metadata timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BackupIntegrityError("backup metadata timestamp needs timezone")


def _validate_metadata(
    metadata: BackupIntegrityMetadata,
    backup_file: Path,
) -> None:
    if type(metadata.format_version) is not int or metadata.format_version != 1:
        raise BackupIntegrityError("unsupported backup metadata version")
    if not isinstance(metadata.filename, str) or metadata.filename != backup_file.name:
        raise BackupIntegrityError("backup metadata filename mismatch")
    if metadata.filename in {"", ".", ".."} or any(
        sep in metadata.filename for sep in ("/", "\\")
    ):
        raise BackupIntegrityError("backup metadata filename is unsafe")
    if not isinstance(metadata.backup_format, str) or metadata.backup_format not in _BACKUP_FORMATS:
        raise BackupIntegrityError("unknown backup format")
    if metadata.backup_format == "package_v1" and not metadata.filename.endswith(".qbbackup"):
        raise BackupIntegrityError("backup metadata format mismatches filename")
    if metadata.backup_format == "legacy_sql_gzip" and not metadata.filename.endswith(".sql.gz"):
        raise BackupIntegrityError("backup metadata format mismatches filename")
    if metadata.sha256 is not None and (
        not isinstance(metadata.sha256, str)
        or _SHA256_PATTERN.fullmatch(metadata.sha256) is None
    ):
        raise BackupIntegrityError("invalid backup SHA-256")
    if type(metadata.size_bytes) is not int or metadata.size_bytes < 0:
        raise BackupIntegrityError("invalid backup size")
    if not isinstance(metadata.note, str):
        raise BackupIntegrityError("invalid backup note")
    if not isinstance(metadata.verification_state, str) or metadata.verification_state not in _VERIFICATION_STATES:
        raise BackupIntegrityError("invalid verification state")
    if metadata.verification_state in {"verified", "checksum_recorded"} and metadata.sha256 is None:
        raise BackupIntegrityError("verified backup metadata needs a checksum")
    _validate_timestamp(metadata.created_at, nullable=False)
    _validate_timestamp(metadata.last_verified_at, nullable=True)
