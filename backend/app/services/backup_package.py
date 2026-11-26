"""版本化数据库与题目图片备份包的格式与校验基础。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import threading
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal, Sequence

from app.services.backup_integrity import publish_no_replace


_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_TOP_LEVEL_FIELDS = {
    "format",
    "format_version",
    "created_at",
    "app_version",
    "database",
    "assets",
}
_DATABASE_FIELDS = {
    "type",
    "path",
    "sha256",
    "size_bytes",
    "alembic_revision",
}
_ASSET_FIELDS = {"path", "archive_path", "sha256", "size_bytes"}
_COPY_CHUNK_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)


class BackupPackageValidationError(ValueError):
    """备份包格式或内容不满足安全约束。"""


class BackupPackageLimitError(BackupPackageValidationError):
    """备份包超过配置的资源预算。"""


class BackupPackageOperationError(RuntimeError):
    """备份包文件操作失败。"""


@dataclass(frozen=True)
class PackageLimits:
    """以字节/条目为单位的备份包资源预算。"""

    max_archive_bytes: int
    max_unpacked_bytes: int
    max_asset_bytes: int
    max_entries: int
    max_manifest_bytes: int

    def __post_init__(self) -> None:
        for field_name in (
            "max_archive_bytes",
            "max_unpacked_bytes",
            "max_asset_bytes",
            "max_entries",
            "max_manifest_bytes",
        ):
            value = getattr(self, field_name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{field_name} must be a positive integer")


@dataclass(frozen=True)
class AssetManifestEntry:
    path: str
    archive_path: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class DatabaseManifestEntry:
    type: Literal["sqlite"]
    path: str
    sha256: str
    size_bytes: int
    alembic_revision: str


@dataclass(frozen=True)
class BackupPackageManifest:
    format: Literal["question-bank-backup"]
    format_version: Literal[1]
    created_at: str
    app_version: str
    database: DatabaseManifestEntry
    assets: tuple[AssetManifestEntry, ...]

    def to_json_bytes(self) -> bytes:
        value = {
            "format": self.format,
            "format_version": self.format_version,
            "created_at": self.created_at,
            "app_version": self.app_version,
            "database": {
                "type": self.database.type,
                "path": self.database.path,
                "sha256": self.database.sha256,
                "size_bytes": self.database.size_bytes,
                "alembic_revision": self.database.alembic_revision,
            },
            "assets": [
                {
                    "path": asset.path,
                    "archive_path": asset.archive_path,
                    "sha256": asset.sha256,
                    "size_bytes": asset.size_bytes,
                }
                for asset in self.assets
            ],
        }
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")


@dataclass(frozen=True)
class PublishedBackupPackage:
    path: Path
    sha256: str
    manifest: BackupPackageManifest
    asset_count: int
    asset_bytes: int


@dataclass(frozen=True)
class PreparedBackupPackage:
    operation_id: str
    staging_root: Path
    database_dump: Path
    asset_root: Path
    manifest: BackupPackageManifest
    package_sha256: str


@dataclass(frozen=True)
class AssetInstallResult:
    restored_count: int
    reused_count: int


@dataclass(frozen=True)
class _AssetInstallPlan:
    entry: AssetManifestEntry
    source: Path
    target: Path
    reuse: bool


class BackupPackageManager:
    """创建并验证版本化备份包。"""

    def __init__(self, limits: PackageLimits):
        self._limits = limits
        self._owned_staging_roots: set[Path] = set()
        self._ownership_lock = threading.Lock()

    async def create(
        self,
        *,
        database_dump: Path,
        asset_paths: Sequence[str],
        upload_root: Path,
        destination: Path,
        alembic_revision: str,
        created_at: datetime,
        app_version: str,
    ) -> PublishedBackupPackage:
        return await asyncio.to_thread(
            self.create_sync,
            database_dump=database_dump,
            asset_paths=asset_paths,
            upload_root=upload_root,
            destination=destination,
            alembic_revision=alembic_revision,
            created_at=created_at,
            app_version=app_version,
        )

    def create_sync(
        self,
        *,
        database_dump: Path,
        asset_paths: Sequence[str],
        upload_root: Path,
        destination: Path,
        alembic_revision: str,
        created_at: datetime,
        app_version: str,
    ) -> PublishedBackupPackage:
        if destination.suffix != ".qbbackup":
            raise BackupPackageValidationError(
                "backup package destination must use .qbbackup"
            )
        if destination.exists():
            raise BackupPackageOperationError("backup destination already exists")
        if not destination.parent.is_dir():
            raise BackupPackageOperationError(
                "backup destination directory does not exist"
            )
        if not database_dump.is_file() or database_dump.is_symlink():
            raise BackupPackageValidationError(
                "database dump must be a regular non-symlink file"
            )
        revision = _require_nonempty_string(
            alembic_revision,
            "database alembic_revision",
        )
        version = _require_nonempty_string(app_version, "app_version")
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise BackupPackageValidationError(
                "created_at must include a timezone"
            )

        normalized_paths = [
            validate_asset_path(value).as_posix() for value in asset_paths
        ]
        if len(set(normalized_paths)) != len(normalized_paths):
            raise BackupPackageValidationError("duplicate asset path")
        normalized_paths.sort()
        resolved_assets = [
            (
                relative,
                _resolve_asset_source(upload_root, relative),
            )
            for relative in normalized_paths
        ]

        database_sha256, database_size = _hash_file(database_dump)
        asset_entries: list[AssetManifestEntry] = []
        asset_bytes = 0
        for relative, source in resolved_assets:
            sha256, size_bytes = _hash_file(source)
            asset_entries.append(
                AssetManifestEntry(
                    path=relative,
                    archive_path=f"assets/{relative}",
                    sha256=sha256,
                    size_bytes=size_bytes,
                )
            )
            asset_bytes += size_bytes

        timestamp = (
            created_at.astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z")
        )
        manifest = BackupPackageManifest(
            format="question-bank-backup",
            format_version=1,
            created_at=timestamp,
            app_version=version,
            database=DatabaseManifestEntry(
                type="sqlite",
                path="database.sql.gz",
                sha256=database_sha256,
                size_bytes=database_size,
                alembic_revision=revision,
            ),
            assets=tuple(asset_entries),
        )

        temporary = destination.parent / (
            f".{destination.name}.{uuid.uuid4().hex}.tmp"
        )
        descriptor: int | None = None
        try:
            descriptor = os.open(
                temporary,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            os.close(descriptor)
            descriptor = None
            with zipfile.ZipFile(
                temporary,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                allowZip64=True,
            ) as archive:
                archive.writestr("manifest.json", manifest.to_json_bytes())
                archive.write(database_dump, "database.sql.gz")
                for entry, (_, source) in zip(
                    manifest.assets,
                    resolved_assets,
                    strict=True,
                ):
                    archive.write(source, entry.archive_path)

            verified = _verify_created_package(temporary, self._limits)
            if verified != manifest:
                raise BackupPackageValidationError(
                    "created package manifest changed during verification"
                )
            package_sha256, _ = _hash_file(temporary)
            publish_no_replace(temporary, destination)
            return PublishedBackupPackage(
                path=destination,
                sha256=package_sha256,
                manifest=manifest,
                asset_count=len(manifest.assets),
                asset_bytes=asset_bytes,
            )
        except (
            BackupPackageValidationError,
            BackupPackageLimitError,
            BackupPackageOperationError,
        ):
            raise
        except (OSError, zipfile.BadZipFile) as exc:
            raise BackupPackageOperationError(
                "backup package file operation failed"
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError as exc:
                    logger.warning(
                        "failed to clean owned backup package temporary: %s",
                        type(exc).__name__,
                    )

    async def prepare(self, package_path: Path) -> PreparedBackupPackage:
        return await asyncio.to_thread(self.prepare_sync, package_path)

    def prepare_sync(self, package_path: Path) -> PreparedBackupPackage:
        if package_path.suffix != ".qbbackup":
            raise BackupPackageValidationError(
                "backup package must use .qbbackup"
            )
        if package_path.is_symlink() or not package_path.is_file():
            raise BackupPackageValidationError(
                "backup package must be a regular non-symlink file"
            )
        operation_id = uuid.uuid4().hex
        staging_root = (
            package_path.parent / f".qbrestore-{operation_id}"
        ).resolve()
        created = False
        try:
            package_sha256, _ = _hash_file(package_path)
            manifest = _verify_created_package(package_path, self._limits)
            staging_root.mkdir(mode=0o700)
            created = True
            asset_root = staging_root / "assets"
            asset_root.mkdir()
            database_dump = staging_root / manifest.database.path

            with zipfile.ZipFile(package_path, mode="r") as archive:
                checked_manifest, infos, manifest_size = (
                    _validated_archive_metadata(archive, self._limits)
                )
                if checked_manifest != manifest:
                    raise BackupPackageValidationError(
                        "backup package changed during preparation"
                    )
                total_unpacked = manifest_size
                total_unpacked = _extract_member(
                    archive=archive,
                    info=infos[manifest.database.path],
                    destination=database_dump,
                    expected_sha256=manifest.database.sha256,
                    expected_size=manifest.database.size_bytes,
                    member_limit=self._limits.max_unpacked_bytes,
                    total_unpacked=total_unpacked,
                    total_limit=self._limits.max_unpacked_bytes,
                )
                for asset in manifest.assets:
                    destination = asset_root.joinpath(
                        *PurePosixPath(asset.path).parts
                    )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    total_unpacked = _extract_member(
                        archive=archive,
                        info=infos[asset.archive_path],
                        destination=destination,
                        expected_sha256=asset.sha256,
                        expected_size=asset.size_bytes,
                        member_limit=self._limits.max_asset_bytes,
                        total_unpacked=total_unpacked,
                        total_limit=self._limits.max_unpacked_bytes,
                    )

            final_sha256, _ = _hash_file(package_path)
            if final_sha256 != package_sha256:
                raise BackupPackageValidationError(
                    "backup package changed during preparation"
                )
            with self._ownership_lock:
                self._owned_staging_roots.add(staging_root)
            return PreparedBackupPackage(
                operation_id=operation_id,
                staging_root=staging_root,
                database_dump=database_dump,
                asset_root=asset_root,
                manifest=manifest,
                package_sha256=package_sha256,
            )
        except BackupPackageValidationError:
            raise
        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            raise BackupPackageValidationError(
                "backup package is not a valid ZIP archive"
            ) from exc
        finally:
            if created:
                with self._ownership_lock:
                    retained = staging_root in self._owned_staging_roots
                if not retained:
                    _remove_staging_root(staging_root, operation_id)

    async def discard(self, prepared: PreparedBackupPackage) -> None:
        await asyncio.to_thread(self.discard_sync, prepared)

    def discard_sync(self, prepared: PreparedBackupPackage) -> None:
        staging_root = prepared.staging_root.resolve()
        with self._ownership_lock:
            if staging_root not in self._owned_staging_roots:
                raise BackupPackageOperationError(
                    "staging directory is not owned by this manager"
                )
        _remove_staging_root(staging_root, prepared.operation_id)
        with self._ownership_lock:
            self._owned_staging_roots.discard(staging_root)

    async def install_assets(
        self,
        prepared: PreparedBackupPackage,
        upload_root: Path,
    ) -> AssetInstallResult:
        return await asyncio.to_thread(
            self.install_assets_sync,
            prepared,
            upload_root,
        )

    def install_assets_sync(
        self,
        prepared: PreparedBackupPackage,
        upload_root: Path,
    ) -> AssetInstallResult:
        staging_root = prepared.staging_root.resolve()
        with self._ownership_lock:
            if staging_root not in self._owned_staging_roots:
                raise BackupPackageOperationError(
                    "prepared package is not owned by this manager"
                )
        if upload_root.is_symlink():
            raise BackupPackageValidationError(
                "upload root must not be a symlink"
            )
        try:
            resolved_upload_root = upload_root.resolve(strict=True)
        except OSError as exc:
            raise BackupPackageValidationError(
                "upload root is unavailable"
            ) from exc
        if not resolved_upload_root.is_dir():
            raise BackupPackageValidationError(
                "upload root must be a directory"
            )

        plans: list[_AssetInstallPlan] = []
        for entry in prepared.manifest.assets:
            source = _resolve_asset_source(prepared.asset_root, entry.path)
            source_sha256, source_size = _hash_file(source)
            if (
                source_size != entry.size_bytes
                or source_sha256 != entry.sha256
            ):
                raise BackupPackageValidationError(
                    "staged asset does not match manifest"
                )
            target = resolved_upload_root.joinpath(
                *PurePosixPath(entry.path).parts
            )
            reuse = _preflight_asset_target(
                upload_root=resolved_upload_root,
                target=target,
                entry=entry,
            )
            plans.append(
                _AssetInstallPlan(
                    entry=entry,
                    source=source,
                    target=target,
                    reuse=reuse,
                )
            )

        restored_count = 0
        reused_count = sum(plan.reuse for plan in plans)
        try:
            for plan in plans:
                if plan.reuse:
                    continue
                restored = _publish_missing_asset(
                    source=plan.source,
                    target=plan.target,
                    entry=plan.entry,
                    operation_id=prepared.operation_id,
                )
                if restored:
                    restored_count += 1
                else:
                    reused_count += 1
        except BackupPackageValidationError:
            if restored_count:
                logger.warning(
                    "asset installation incomplete operation=%s restored=%d",
                    prepared.operation_id,
                    restored_count,
                )
            raise
        except OSError as exc:
            if restored_count:
                logger.warning(
                    "asset installation incomplete operation=%s restored=%d",
                    prepared.operation_id,
                    restored_count,
                )
            raise BackupPackageOperationError(
                "asset installation file operation failed"
            ) from exc
        return AssetInstallResult(
            restored_count=restored_count,
            reused_count=reused_count,
        )


def validate_asset_path(value: str) -> PurePosixPath:
    """校验并返回规范的题目图片相对路径。"""

    if not isinstance(value, str) or not value:
        raise BackupPackageValidationError("asset path must be a non-empty string")
    if "\x00" in value:
        raise BackupPackageValidationError("asset path contains NUL")
    if "\\" in value:
        raise BackupPackageValidationError("asset path must use forward slashes")
    if value.startswith("/") or _DRIVE_RE.match(value):
        raise BackupPackageValidationError("asset path must be relative")
    if value.endswith("/") or "//" in value:
        raise BackupPackageValidationError("asset path is not canonical")

    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise BackupPackageValidationError("asset path is not canonical")
    if len(path.parts) < 3 or path.parts[0] != "q":
        raise BackupPackageValidationError("asset path must be under q/")
    if any(part in {"", ".", ".."} for part in path.parts):
        raise BackupPackageValidationError("asset path contains a dot segment")
    return path


def parse_manifest(
    raw: bytes,
    limits: PackageLimits,
) -> BackupPackageManifest:
    """严格解析版本 1 manifest，不执行任何文件系统操作。"""

    if not isinstance(raw, bytes):
        raise BackupPackageValidationError("manifest must be bytes")
    if len(raw) > limits.max_manifest_bytes:
        raise BackupPackageLimitError("manifest exceeds configured byte limit")

    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_object_without_duplicates,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupPackageValidationError("manifest is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise BackupPackageValidationError("manifest root must be an object")
    _require_exact_fields(value, _TOP_LEVEL_FIELDS, "manifest fields")

    if value["format"] != "question-bank-backup":
        raise BackupPackageValidationError("unsupported manifest format")
    if type(value["format_version"]) is not int or value["format_version"] != 1:
        raise BackupPackageValidationError("unsupported manifest version")
    _validate_timestamp(value["created_at"])
    app_version = _require_nonempty_string(value["app_version"], "app_version")

    database_value = value["database"]
    if not isinstance(database_value, dict):
        raise BackupPackageValidationError("database must be an object")
    _require_exact_fields(database_value, _DATABASE_FIELDS, "database fields")
    if database_value["type"] != "sqlite":
        raise BackupPackageValidationError("unsupported database type")
    if database_value["path"] != "database.sql.gz":
        raise BackupPackageValidationError("invalid database path")
    database = DatabaseManifestEntry(
        type="sqlite",
        path="database.sql.gz",
        sha256=_validate_sha256(database_value["sha256"], "database sha256"),
        size_bytes=_validate_size(database_value["size_bytes"], "database size"),
        alembic_revision=_require_nonempty_string(
            database_value["alembic_revision"],
            "database alembic_revision",
        ),
    )

    asset_values = value["assets"]
    if not isinstance(asset_values, list):
        raise BackupPackageValidationError("assets must be an array")
    assets: list[AssetManifestEntry] = []
    seen_paths: set[str] = set()
    previous_path: str | None = None
    for index, asset_value in enumerate(asset_values):
        if not isinstance(asset_value, dict):
            raise BackupPackageValidationError(f"asset {index} must be an object")
        _require_exact_fields(asset_value, _ASSET_FIELDS, "asset fields")
        path = validate_asset_path(asset_value["path"]).as_posix()
        if path in seen_paths:
            raise BackupPackageValidationError("duplicate asset path")
        if previous_path is not None and path < previous_path:
            raise BackupPackageValidationError("assets must be sorted by path")
        archive_path = asset_value["archive_path"]
        if archive_path != f"assets/{path}":
            raise BackupPackageValidationError("asset archive_path does not match path")
        assets.append(
            AssetManifestEntry(
                path=path,
                archive_path=archive_path,
                sha256=_validate_sha256(asset_value["sha256"], "asset sha256"),
                size_bytes=_validate_size(asset_value["size_bytes"], "asset size"),
            )
        )
        seen_paths.add(path)
        previous_path = path

    return BackupPackageManifest(
        format="question-bank-backup",
        format_version=1,
        created_at=value["created_at"],
        app_version=app_version,
        database=database,
        assets=tuple(assets),
    )


def _require_exact_fields(
    value: dict[str, object],
    expected: set[str],
    label: str,
) -> None:
    if set(value) != expected:
        raise BackupPackageValidationError(f"invalid {label}")


def _object_without_duplicates(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise BackupPackageValidationError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _require_nonempty_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise BackupPackageValidationError(f"{label} must be a non-empty string")
    return value


def _validate_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise BackupPackageValidationError(f"{label} must be lowercase SHA-256")
    return value


def _validate_size(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise BackupPackageValidationError(f"{label} must be a non-negative integer")
    return value


def _validate_timestamp(value: object) -> None:
    if not isinstance(value, str) or not value:
        raise BackupPackageValidationError("created_at must be a timestamp")
    normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    try:
        timestamp = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise BackupPackageValidationError("created_at must be an ISO timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise BackupPackageValidationError("created_at must include a timezone")


def _resolve_asset_source(upload_root: Path, relative: str) -> Path:
    if upload_root.is_symlink():
        raise BackupPackageValidationError("upload root must not be a symlink")
    try:
        resolved_root = upload_root.resolve(strict=True)
    except OSError as exc:
        raise BackupPackageValidationError("upload root is unavailable") from exc
    if not resolved_root.is_dir():
        raise BackupPackageValidationError("upload root must be a directory")

    current = upload_root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise BackupPackageValidationError("asset path contains a symlink")
    try:
        resolved = current.resolve(strict=True)
    except OSError as exc:
        raise BackupPackageValidationError("referenced asset is missing") from exc
    if not resolved.is_relative_to(resolved_root):
        raise BackupPackageValidationError("asset path escapes upload root")
    if not resolved.is_file():
        raise BackupPackageValidationError("referenced asset is not a file")
    return resolved


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size_bytes = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_COPY_CHUNK_BYTES), b""):
            digest.update(chunk)
            size_bytes += len(chunk)
    return digest.hexdigest(), size_bytes


def _verify_created_package(
    package_path: Path,
    limits: PackageLimits,
) -> BackupPackageManifest:
    if package_path.stat().st_size > limits.max_archive_bytes:
        raise BackupPackageLimitError(
            "backup package exceeds configured archive limit"
        )
    with zipfile.ZipFile(package_path, mode="r") as archive:
        manifest, infos, manifest_size = _validated_archive_metadata(
            archive,
            limits,
        )
        total_unpacked = manifest_size
        total_unpacked = _verify_member(
            archive=archive,
            info=infos[manifest.database.path],
            expected_sha256=manifest.database.sha256,
            expected_size=manifest.database.size_bytes,
            member_limit=limits.max_unpacked_bytes,
            total_unpacked=total_unpacked,
            total_limit=limits.max_unpacked_bytes,
        )
        for asset in manifest.assets:
            total_unpacked = _verify_member(
                archive=archive,
                info=infos[asset.archive_path],
                expected_sha256=asset.sha256,
                expected_size=asset.size_bytes,
                member_limit=limits.max_asset_bytes,
                total_unpacked=total_unpacked,
                total_limit=limits.max_unpacked_bytes,
            )
        return manifest


def _validated_archive_metadata(
    archive: zipfile.ZipFile,
    limits: PackageLimits,
) -> tuple[BackupPackageManifest, dict[str, zipfile.ZipInfo], int]:
    infos_list = archive.infolist()
    if len(infos_list) > limits.max_entries:
        raise BackupPackageLimitError(
            "backup package exceeds configured entry limit"
        )
    names = [info.filename for info in infos_list]
    if len(names) != len(set(names)):
        raise BackupPackageValidationError(
            "backup package contains duplicate entries"
        )
    for info in infos_list:
        _validate_zip_info(info)
    infos = {info.filename: info for info in infos_list}
    manifest_info = infos.get("manifest.json")
    if manifest_info is None:
        raise BackupPackageValidationError(
            "backup package is missing manifest"
        )
    manifest_raw = _read_bounded_member(
        archive,
        manifest_info,
        limits.max_manifest_bytes,
        "manifest",
    )
    manifest = parse_manifest(manifest_raw, limits)
    expected_names = {
        "manifest.json",
        manifest.database.path,
        *(asset.archive_path for asset in manifest.assets),
    }
    if set(infos) != expected_names:
        raise BackupPackageValidationError(
            "backup package entry set does not match manifest"
        )

    declared_total = sum(info.file_size for info in infos_list)
    if declared_total > limits.max_unpacked_bytes:
        raise BackupPackageLimitError(
            "backup package exceeds configured unpacked limit"
        )
    if infos[manifest.database.path].file_size != manifest.database.size_bytes:
        raise BackupPackageValidationError(
            "database entry size does not match manifest"
        )
    for asset in manifest.assets:
        info = infos[asset.archive_path]
        if asset.size_bytes > limits.max_asset_bytes:
            raise BackupPackageLimitError(
                "asset exceeds configured byte limit"
            )
        if info.file_size != asset.size_bytes:
            raise BackupPackageValidationError(
                "asset entry size does not match manifest"
            )
    return manifest, infos, len(manifest_raw)


def _validate_zip_info(info: zipfile.ZipInfo) -> None:
    _validate_archive_member_name(info.filename)
    if info.flag_bits & 0x1:
        raise BackupPackageValidationError(
            "encrypted backup package entries are not supported"
        )
    if info.is_dir():
        raise BackupPackageValidationError(
            "backup package entries must be regular files"
        )
    if info.create_system == 3:
        unix_mode = info.external_attr >> 16
        file_type = stat.S_IFMT(unix_mode)
        if file_type not in {0, stat.S_IFREG}:
            raise BackupPackageValidationError(
                "backup package entries must be regular files"
            )


def _validate_archive_member_name(value: str) -> PurePosixPath:
    if not value or "\x00" in value or "\\" in value:
        raise BackupPackageValidationError(
            "backup package contains an invalid member name"
        )
    if value.startswith("/") or _DRIVE_RE.match(value):
        raise BackupPackageValidationError(
            "backup package member name must be relative"
        )
    if value.endswith("/") or "//" in value:
        raise BackupPackageValidationError(
            "backup package contains a noncanonical member name"
        )
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise BackupPackageValidationError(
            "backup package contains an unsafe member name"
        )
    return path


def _read_bounded_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    limit: int,
    label: str,
) -> bytes:
    chunks: list[bytes] = []
    size_bytes = 0
    with archive.open(info, mode="r") as stream:
        while True:
            chunk = stream.read(min(_COPY_CHUNK_BYTES, limit + 1))
            if not chunk:
                break
            size_bytes += len(chunk)
            if size_bytes > limit:
                raise BackupPackageLimitError(
                    f"{label} exceeds configured byte limit"
                )
            chunks.append(chunk)
    if size_bytes != info.file_size:
        raise BackupPackageValidationError(
            f"{label} size does not match ZIP metadata"
        )
    return b"".join(chunks)


def _verify_member(
    *,
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    expected_sha256: str,
    expected_size: int,
    member_limit: int,
    total_unpacked: int,
    total_limit: int,
) -> int:
    return _stream_member(
        archive=archive,
        info=info,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        member_limit=member_limit,
        total_unpacked=total_unpacked,
        total_limit=total_limit,
        target=None,
    )


def _extract_member(
    *,
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    destination: Path,
    expected_sha256: str,
    expected_size: int,
    member_limit: int,
    total_unpacked: int,
    total_limit: int,
) -> int:
    descriptor: int | None = None
    try:
        descriptor = os.open(
            destination,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
        with os.fdopen(descriptor, "wb") as target:
            descriptor = None
            result = _stream_member(
                archive=archive,
                info=info,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                member_limit=member_limit,
                total_unpacked=total_unpacked,
                total_limit=total_limit,
                target=target,
            )
            target.flush()
            os.fsync(target.fileno())
        return result
    except Exception:
        if destination.exists():
            try:
                destination.unlink()
            except OSError as exc:
                logger.warning(
                    "failed to clean incomplete staged package member: %s",
                    type(exc).__name__,
                )
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _stream_member(
    *,
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    expected_sha256: str,
    expected_size: int,
    member_limit: int,
    total_unpacked: int,
    total_limit: int,
    target: BinaryIO | None,
) -> int:
    digest = hashlib.sha256()
    member_size = 0
    with archive.open(info, mode="r") as source:
        while True:
            chunk = source.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            member_size += len(chunk)
            total_unpacked += len(chunk)
            if member_size > member_limit:
                raise BackupPackageLimitError(
                    "backup package member exceeds configured byte limit"
                )
            if total_unpacked > total_limit:
                raise BackupPackageLimitError(
                    "backup package exceeds configured unpacked limit"
                )
            digest.update(chunk)
            if target is not None:
                target.write(chunk)
    if member_size != expected_size or member_size != info.file_size:
        raise BackupPackageValidationError(
            "backup package member size does not match manifest"
        )
    if digest.hexdigest() != expected_sha256:
        raise BackupPackageValidationError(
            "backup package member hash does not match manifest"
        )
    return total_unpacked


def _preflight_asset_target(
    *,
    upload_root: Path,
    target: Path,
    entry: AssetManifestEntry,
) -> bool:
    _ensure_safe_target_parent(
        upload_root=upload_root,
        target=target,
        create=False,
    )
    return _existing_target_matches(
        upload_root=upload_root,
        target=target,
        entry=entry,
    )


def _ensure_safe_target_parent(
    *,
    upload_root: Path,
    target: Path,
    create: bool,
) -> None:
    try:
        relative = target.relative_to(upload_root)
    except ValueError as exc:
        raise BackupPackageValidationError(
            "asset target escapes upload root"
        ) from exc
    current = upload_root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise BackupPackageValidationError(
                "asset target parent contains a symlink"
            )
        if not current.exists() and create:
            try:
                current.mkdir()
            except FileExistsError:
                pass
        if current.exists():
            if current.is_symlink():
                raise BackupPackageValidationError(
                    "asset target parent contains a symlink"
                )
            if not current.is_dir():
                raise BackupPackageValidationError(
                    "asset target parent is not a directory"
                )
            try:
                resolved = current.resolve(strict=True)
            except OSError as exc:
                raise BackupPackageValidationError(
                    "asset target parent is unavailable"
                ) from exc
            if not resolved.is_relative_to(upload_root):
                raise BackupPackageValidationError(
                    "asset target parent escapes upload root"
                )


def _existing_target_matches(
    *,
    upload_root: Path,
    target: Path,
    entry: AssetManifestEntry,
) -> bool:
    if target.is_symlink():
        raise BackupPackageValidationError(
            "asset target must not be a symlink"
        )
    if not target.exists():
        return False
    try:
        resolved = target.resolve(strict=True)
    except OSError as exc:
        raise BackupPackageValidationError(
            "asset target is unavailable"
        ) from exc
    if not resolved.is_relative_to(upload_root) or not resolved.is_file():
        raise BackupPackageValidationError(
            "asset target is not a regular file under upload root"
        )
    sha256, size_bytes = _hash_file(resolved)
    if size_bytes != entry.size_bytes or sha256 != entry.sha256:
        raise BackupPackageValidationError(
            "asset target conflict: existing content differs"
        )
    return True


def _publish_missing_asset(
    *,
    source: Path,
    target: Path,
    entry: AssetManifestEntry,
    operation_id: str,
) -> bool:
    upload_root = target
    for _ in PurePosixPath(entry.path).parts:
        upload_root = upload_root.parent
    upload_root = upload_root.resolve(strict=True)
    _ensure_safe_target_parent(
        upload_root=upload_root,
        target=target,
        create=True,
    )
    if _existing_target_matches(
        upload_root=upload_root,
        target=target,
        entry=entry,
    ):
        return False

    temporary = target.parent / (
        f".{target.name}.{operation_id}.{uuid.uuid4().hex}.tmp"
    )
    try:
        _copy_asset_to_temporary(source, temporary)
        sha256, size_bytes = _hash_file(temporary)
        if size_bytes != entry.size_bytes or sha256 != entry.sha256:
            raise BackupPackageValidationError(
                "asset temporary copy does not match manifest"
            )
        if _existing_target_matches(
            upload_root=upload_root,
            target=target,
            entry=entry,
        ):
            return False
        try:
            os.link(temporary, target)
        except FileExistsError:
            if _existing_target_matches(
                upload_root=upload_root,
                target=target,
                entry=entry,
            ):
                return False
            raise
        return True
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError as exc:
                logger.warning(
                    "failed to clean asset installation temporary "
                    "operation=%s relative=%s error=%s",
                    operation_id,
                    entry.path,
                    type(exc).__name__,
                )


def _copy_asset_to_temporary(source: Path, temporary: Path) -> None:
    descriptor: int | None = None
    try:
        descriptor = os.open(
            temporary,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
        with source.open("rb") as source_stream:
            with os.fdopen(descriptor, "wb") as target_stream:
                descriptor = None
                while True:
                    chunk = source_stream.read(_COPY_CHUNK_BYTES)
                    if not chunk:
                        break
                    target_stream.write(chunk)
                target_stream.flush()
                os.fsync(target_stream.fileno())
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _remove_staging_root(staging_root: Path, operation_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", operation_id):
        raise BackupPackageOperationError("invalid staging operation ID")
    if staging_root.name != f".qbrestore-{operation_id}":
        raise BackupPackageOperationError("invalid staging directory ownership")
    if staging_root.is_symlink():
        raise BackupPackageOperationError(
            "staging directory must not be a symlink"
        )
    if staging_root.exists():
        shutil.rmtree(staging_root)
