"""备份服务 — 创建、清理、还原。

- SQLite: 使用 iterdump() 生成 SQL 文本备份
- MySQL: 使用 subprocess 调用 mysqldump（密码经环境变量传递，不暴露在命令行）
- 阻塞 IO 通过 asyncio.to_thread 执行，避免卡住事件循环
- 清理策略：保留最近 N 个，删除旧备份
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import subprocess
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypeVar

from sqlalchemy import select
from app.config import settings
from app.database import engine, async_session_factory
from app.models.backup import Backup
from app.models.question import Question
from app.exceptions import BadRequestError, ConflictError, NotFoundError
from app.services.backup_package import (
    AssetInstallResult,
    BackupPackageManager,
    BackupPackageValidationError,
    PackageLimits,
    PreparedBackupPackage,
    PublishedBackupPackage,
    validate_asset_path,
)
from app.services.backup_integrity import (
    BackupIntegrityError,
    BackupIntegrityMetadata,
    hash_file,
    metadata_path,
    publish_no_replace,
    read_metadata,
    replace_metadata,
    write_metadata_new,
)
from app.services.maintenance_service import maintenance_coordinator
from app.services.image_lifecycle import complete_thread
from app.services.mysql_dump import dump_to_gzip
from app.services.sqlite_restore import (
    PreparedRestore,
    RestoreResult,
    RestoreRolledBackError,
    RestoreSwitchError,
    RestoreValidationError,
    RestoreUnrecoverableError,
    SQLiteRestoreManager,
    resolve_alembic_head,
)


logger = logging.getLogger(__name__)
_T = TypeVar("_T")


@dataclass(frozen=True)
class BackupFileDescriptor:
    """已在备份根目录内安全识别的备份文件。"""

    path: Path
    filename: str
    backup_format: Literal["package_v1", "legacy_sql_gzip"]
    includes_assets: bool


@dataclass(frozen=True)
class BackupPresentation:
    filename: str
    backup_format: Literal["package_v1", "legacy_sql_gzip"]
    includes_assets: bool
    sha256: str | None
    verification_state: Literal[
        "verified", "checksum_recorded", "unverified", "missing", "corrupt"
    ]


class BackupService:
    """数据库备份与还原服务。"""

    BACKUP_EXT: str = ".sql.gz"
    PACKAGE_EXT: str = ".qbbackup"

    def __init__(self) -> None:
        self._delete_lock = asyncio.Lock()
        self._retention_lock = asyncio.Lock()
        self.export_restore_guard = None

    @property
    def _backup_root(self) -> Path:
        """始终使用当前配置，便于隔离部署与测试环境。"""

        return settings.backup_dir_path

    # ----------------------------------------------------------------
    # 创建备份
    # ----------------------------------------------------------------

    async def create(self, note: str = "") -> Backup:
        """创建数据库备份。

        Args:
            note: 备份备注。

        Returns:
            新建的 Backup ORM 记录。
        """
        if settings.DB_TYPE == "sqlite":
            if settings.APP_WORKER_COUNT != 1:
                raise ConflictError("多 worker 部署暂不支持安全在线备份")
            async with maintenance_coordinator.reserve_operation(
                "backup_create"
            ) as operation_id:
                record = await self._create_sqlite_package(note, operation_id)
                await self._retention_after_create()
                return record
        if settings.DB_TYPE == "mysql":
            record, cancellation = await self._settle_protected(
                self._create_mysql_backup(note)
            )
            if cancellation is not None:
                raise cancellation
            await self._retention_after_create()
            return record
        raise BadRequestError(f"不支持的数据库类型: {settings.DB_TYPE}")

    async def _retention_after_create(self) -> None:
        """清理失败不改变已成功发布的备份结果。"""

        try:
            await self.cleanup_old()
        except Exception:
            logger.warning("备份已创建，但自动保留清理未完成", exc_info=True)

    async def _create_sqlite_package(
        self,
        note: str,
        operation_id: str,
    ) -> Backup:
        """在单一维护窗口中创建并发布完整 SQLite 备份包。"""

        backup_root = self._backup_root.resolve()
        database_dump = backup_root / f".database.{operation_id}.sql.gz.tmp"
        destination = backup_root / self._generate_package_filename(operation_id)
        published: PublishedBackupPackage | None = None
        manager = BackupPackageManager(self._package_limits())
        try:
            async with maintenance_coordinator.enter(
                "backup_create",
                drain_timeout=settings.SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS,
            ):
                _, dump_cancellation = await self._settle_protected(
                    self._backup_sqlite(database_dump)
                )
                if dump_cancellation is not None:
                    raise dump_cancellation
                asset_paths = await self._collect_asset_paths()
                revision = resolve_alembic_head(
                    Path(__file__).resolve().parents[2] / "alembic.ini",
                    settings.database_url,
                )
                published, package_cancellation = await self._settle_protected(
                    manager.create(
                        database_dump=database_dump,
                        asset_paths=asset_paths,
                        upload_root=settings.upload_dir_path,
                        destination=destination,
                        alembic_revision=revision,
                        created_at=datetime.now(timezone.utc),
                        app_version=settings.APP_VERSION,
                    )
                )
                if package_cancellation is not None:
                    self._remove_cancelled_publication(published, operation_id)
                    raise package_cancellation
        finally:
            try:
                database_dump.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "无法清理 SQLite 备份临时转储: operation_id=%s",
                    operation_id,
                    exc_info=True,
                )

        if published is None:
            raise RuntimeError("SQLite 备份包创建未返回发布结果")
        record, record_cancellation = await self._settle_protected(
            self._finalize_created_file(
                published.path,
                note,
                published.sha256,
                backup_format="package_v1",
            )
        )
        if record_cancellation is not None:
            logger.info(
                "SQLite 备份包在调用方取消前已完整入库: backup_id=%s "
                "operation_id=%s",
                record.id,
                operation_id,
            )
            raise record_cancellation

        logger.info(
            "SQLite 备份包创建完成: backup_id=%s operation_id=%s "
            "format=package_v1 package_sha256=%s asset_count=%s asset_bytes=%s",
            record.id,
            operation_id,
            published.sha256,
            published.asset_count,
            published.asset_bytes,
        )
        return record

    async def _create_mysql_backup(self, note: str) -> Backup:
        """排他暂存、不可覆盖发布，并在记录失败时保全已引用文件。"""

        filename = self._generate_filename()
        destination = self._backup_root / filename
        temporary = self._backup_root / f".{filename}.{uuid.uuid4().hex}.tmp"
        published = False
        try:
            await self._backup_mysql(temporary)
            await asyncio.to_thread(publish_no_replace, temporary, destination)
            published = True
            digest = await asyncio.to_thread(hash_file, destination)
            return await self._finalize_created_file(
                destination,
                note,
                digest,
                backup_format="legacy_sql_gzip",
            )
        except BaseException:
            if published:
                await self._discard_unreferenced_publication(destination)
            raise
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "无法清理 MySQL 备份临时文件: filename=%s",
                    temporary.name,
                    exc_info=True,
                )

    async def _finalize_created_file(
        self,
        destination: Path,
        note: str,
        sha256: str,
        *,
        backup_format: Literal["package_v1", "legacy_sql_gzip"],
    ) -> Backup:
        """先发布完整性记录，再写数据库记录；失败仅清理无引用产物。"""

        try:
            if backup_format == "package_v1":
                metadata = BackupIntegrityMetadata.for_created_package(
                    destination, sha256=sha256, note=note
                )
            else:
                metadata = BackupIntegrityMetadata(
                    format_version=1,
                    filename=destination.name,
                    sha256=sha256,
                    size_bytes=destination.stat().st_size,
                    created_at=datetime.now(timezone.utc).isoformat().replace(
                        "+00:00", "Z"
                    ),
                    note=note,
                    backup_format="legacy_sql_gzip",
                    last_verified_at=None,
                    verification_state="checksum_recorded",
                )
            await asyncio.to_thread(write_metadata_new, destination, metadata)
            return await self._create_record(destination, note)
        except BaseException:
            await self._discard_unreferenced_publication(destination)
            raise

    async def _discard_unreferenced_publication(self, destination: Path) -> None:
        """只有确认无数据库引用后，才移除本次生成的文件及 sidecar。"""

        stored_path = str(destination.resolve())
        try:
            async with async_session_factory() as session:
                referenced = await session.scalar(
                    select(Backup.id).where(Backup.path == stored_path).limit(1)
                )
        except Exception:
            logger.warning(
                "无法确认失败备份是否已有记录，保留文件待核对: filename=%s",
                destination.name,
                exc_info=True,
            )
            return
        if referenced is not None:
            logger.warning(
                "备份记录已入库，保留已引用文件: backup_id=%s filename=%s",
                referenced,
                destination.name,
            )
            return
        if destination.is_symlink() or metadata_path(destination).is_symlink():
            logger.warning("拒绝清理符号链接备份产物: filename=%s", destination.name)
            return
        if destination.parent.resolve() != self._backup_root.resolve():
            logger.warning("拒绝清理备份目录之外的产物: filename=%s", destination.name)
            return
        try:
            metadata_path(destination).unlink(missing_ok=True)
            destination.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "无法清理未入库备份产物: filename=%s",
                destination.name,
                exc_info=True,
            )

    async def _collect_asset_paths(self) -> list[str]:
        """读取稳定数据库状态中的题目图片引用并严格规范化。"""

        try:
            async with async_session_factory() as session:
                result = await session.execute(
                    select(Question.id, Question.images).order_by(Question.id)
                )
                rows = result.all()
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise BackupPackageValidationError(
                "question image references are malformed"
            ) from exc

        normalized: set[str] = set()
        for _question_id, images in rows:
            if images is None:
                continue
            if not isinstance(images, list):
                raise BackupPackageValidationError(
                    "question images must be an array"
                )
            for image in images:
                try:
                    normalized.add(validate_asset_path(image).as_posix())
                except BackupPackageValidationError as exc:
                    raise BackupPackageValidationError(
                        "question image reference is unsafe"
                    ) from exc
        return sorted(normalized)

    async def _create_record(self, destination: Path, note: str) -> Backup:
        size_kb = int(destination.stat().st_size / 1024)
        async with async_session_factory() as session:
            record = Backup(
                path=str(destination.resolve()),
                size_kb=size_kb,
                note=note,
            )
            session.add(record)
            await session.commit()
            return record

    @staticmethod
    async def _settle_protected(
        awaitable: Awaitable[_T],
    ) -> tuple[_T, asyncio.CancelledError | None]:
        """屏蔽调用方取消，等待不可中断操作收敛并返回取消信号。"""

        operation = asyncio.create_task(awaitable)
        cancellation: asyncio.CancelledError | None = None
        caller_task = asyncio.current_task()
        while True:
            try:
                result = await asyncio.shield(operation)
                break
            except asyncio.CancelledError as exc:
                cancellation = cancellation or exc
                if caller_task is not None:
                    caller_task.uncancel()
                if operation.done():
                    result = operation.result()
                    break
        return result, cancellation

    @staticmethod
    def _remove_cancelled_publication(
        published: PublishedBackupPackage,
        operation_id: str,
    ) -> None:
        try:
            published.path.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "调用方取消后无法移除未入库备份包: operation_id=%s",
                operation_id,
                exc_info=True,
            )

    @staticmethod
    def _package_limits() -> PackageLimits:
        mib = 1024 * 1024
        return PackageLimits(
            max_archive_bytes=settings.BACKUP_PACKAGE_MAX_ARCHIVE_MB * mib,
            max_unpacked_bytes=settings.BACKUP_PACKAGE_MAX_UNPACKED_MB * mib,
            max_asset_bytes=settings.BACKUP_PACKAGE_MAX_ASSET_MB * mib,
            max_entries=settings.BACKUP_PACKAGE_MAX_ENTRIES,
            max_manifest_bytes=settings.BACKUP_PACKAGE_MAX_MANIFEST_MB * mib,
        )

    async def _backup_sqlite(self, dest: Path) -> None:
        """SQLite 备份：iterdump() 导出 SQL（阻塞部分放线程执行）。"""
        import aiosqlite

        db_path = Path(settings.SQLITE_PATH).resolve()

        async with aiosqlite.connect(str(db_path)) as conn:
            lines: list[str] = []
            async for line in conn.iterdump():
                lines.append(line)

        sql_content = "\n".join(lines)

        def _write() -> None:
            # SQL literals contain user text; Windows newline translation corrupts it.
            with gzip.open(dest, "wt", encoding="utf-8", newline="") as f:
                f.write(sql_content)

        await asyncio.to_thread(_write)

    async def _backup_mysql(self, dest: Path) -> None:
        """MySQL 备份：调用 mysqldump（密码经 MYSQL_PWD 环境变量传递）。"""
        cmd = [
            "mysqldump",
            f"--host={settings.MYSQL_HOST}",
            f"--port={settings.MYSQL_PORT}",
            f"--user={settings.MYSQL_USER}",
            "--single-transaction",
            "--routines",
            "--triggers",
            settings.MYSQL_DATABASE,
        ]
        env = _mysql_env()

        await complete_thread(
            dump_to_gzip, cmd, env, dest, timeout=120,
            max_raw_bytes=settings.BACKUP_PACKAGE_MAX_UNPACKED_MB * 1024**2,
            max_archive_bytes=settings.BACKUP_PACKAGE_MAX_ARCHIVE_MB * 1024**2,
        )

    # ----------------------------------------------------------------
    # 清理旧备份
    # ----------------------------------------------------------------

    async def cleanup_old(self, keep: int | None = None) -> int:
        """按文件身份清理旧备份，仅保留最近 keep 个可用文件。

        Args:
            keep: 保留数量，默认取配置值。

        Returns:
            删除的备份数量。
        """
        max_keep = keep if keep is not None else settings.MAX_BACKUP_COUNT
        if max_keep < 1:
            raise ValueError("backup retention count must be positive")

        async with self._retention_lock:
            async with async_session_factory() as session:
                rows = list(
                    (
                        await session.scalars(
                            select(Backup).order_by(
                                Backup.created_at.desc(), Backup.id.desc()
                            )
                        )
                    ).all()
                )
            keep_paths: set[str] = set()
            to_delete: list[int] = []
            for row in rows:
                safe_path = await asyncio.to_thread(self._safe_usable_path, row)
                if safe_path is None:
                    continue
                identity = os.path.normcase(str(safe_path))
                if identity not in keep_paths and len(keep_paths) < max_keep:
                    keep_paths.add(identity)
                else:
                    to_delete.append(row.id)

            deleted = 0
            for backup_id in to_delete:
                try:
                    await self.delete(backup_id)
                except ConflictError:
                    logger.warning(
                        "备份完整性冲突，保留记录供管理员核对: backup_id=%s",
                        backup_id,
                    )
                else:
                    deleted += 1
            return deleted

    # ----------------------------------------------------------------
    # 还原
    # ----------------------------------------------------------------

    async def restore(self, backup_id: int) -> RestoreResult:
        """在隔离预演和维护窗口内安全还原 SQLite 数据库。

        Args:
            backup_id: 备份记录 ID。

        Returns:
            原子切换结果与校验摘要。
        """
        if settings.APP_WORKER_COUNT != 1:
            raise ConflictError("多 worker 部署暂不支持安全在线恢复")
        if settings.DB_TYPE != "sqlite":
            raise BadRequestError("安全在线恢复当前仅支持 SQLite")

        async with maintenance_coordinator.reserve_operation(
            "backup_restore"
        ) as reservation_id:
            return await self._restore_reserved_sqlite(
                backup_id,
                reservation_id,
            )

    async def _restore_reserved_sqlite(
        self,
        backup_id: int,
        reservation_id: str,
    ) -> RestoreResult:
        """在已取得进程内恢复预留后完成预演、排空与切换。"""

        async with async_session_factory() as session:
            result = await session.execute(
                select(Backup).where(Backup.id == backup_id)
            )
            record = result.scalar_one_or_none()
            if record is None:
                raise NotFoundError(f"备份不存在: id={backup_id}")
        descriptor = self.describe(record)
        backup_path = descriptor.path
        await self._check_restore_identity(descriptor)
        backup_root = self._backup_root.resolve(strict=True)
        expected_revision = resolve_alembic_head(
            Path(__file__).resolve().parents[2] / "alembic.ini",
            settings.database_url,
        )
        restore_manager = SQLiteRestoreManager(
            live_db=Path(settings.SQLITE_PATH),
            upload_root=settings.upload_dir_path,
            backup_root=backup_root,
            expected_revision=expected_revision,
            max_sql_bytes=settings.SQLITE_RESTORE_MAX_SQL_MB * 1024 * 1024,
        )
        package_manager: BackupPackageManager | None = None
        prepared_package: PreparedBackupPackage | None = None
        prepared_restore: PreparedRestore | None = None
        try:
            if descriptor.backup_format == "package_v1":
                package_manager = BackupPackageManager(self._package_limits())
                prepared_package, cancellation = await self._settle_protected(
                    package_manager.prepare(backup_path)
                )
                if cancellation is not None:
                    raise cancellation
                if (
                    prepared_package.manifest.database.alembic_revision
                    != expected_revision
                ):
                    raise BackupPackageValidationError(
                        "backup package revision does not match application head"
                    )
                expected_assets = frozenset(
                    asset.path for asset in prepared_package.manifest.assets
                )
                prepared_restore, cancellation = await self._settle_protected(
                    restore_manager.prepare(
                        prepared_package.database_dump,
                        candidate_upload_root=prepared_package.asset_root,
                        expected_asset_paths=expected_assets,
                    )
                )
            else:
                prepared_restore, cancellation = await self._settle_protected(
                    restore_manager.prepare(backup_path)
                )
            if cancellation is not None:
                raise cancellation
            if prepared_restore is None:
                raise RuntimeError("SQLite 恢复候选未生成")
            logger.info(
                "SQLite 恢复候选预演完成: backup_id=%s reservation_id=%s "
                "format=%s",
                backup_id,
                reservation_id,
                descriptor.backup_format,
            )

            async with maintenance_coordinator.enter(
                "sqlite_restore",
                drain_timeout=settings.SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS,
            ) as lease:
                try:
                    restore_result, cancellation = await self._settle_protected(
                        self._apply_with_export_guard(
                            operation_id=reservation_id,
                            package_manager=package_manager,
                            prepared_package=prepared_package,
                            restore_manager=restore_manager,
                            prepared_restore=prepared_restore,
                        )
                    )
                    if cancellation is not None:
                        raise cancellation
                except BaseException as exc:
                    guard = self.export_restore_guard
                    if isinstance(exc, RestoreUnrecoverableError) or (
                        guard is not None and guard.intent_path.exists()
                    ):
                        lease.hold_unavailable('还原对账未完成，系统保持不可用')
                    raise
        finally:
            if prepared_restore is not None:
                restore_manager.discard(prepared_restore)
            if package_manager is not None and prepared_package is not None:
                _, discard_cancellation = await self._settle_protected(
                    package_manager.discard(prepared_package)
                )
                if discard_cancellation is not None:
                    raise discard_cancellation

        logger.info(
            "SQLite 恢复完成: backup_id=%s operation_id=%s format=%s "
            "restored_assets=%s reused_assets=%s revision=%s",
            backup_id,
            restore_result.operation_id,
            restore_result.backup_format,
            restore_result.restored_asset_count,
            restore_result.reused_asset_count,
            restore_result.validation.revision,
        )
        return restore_result

    async def _apply_with_export_guard(self, *, operation_id, package_manager,
                                       prepared_package, restore_manager, prepared_restore):
        """The caller shields swap AND revocation while still holding maintenance."""
        guard = self.export_restore_guard
        if guard is not None:
            await guard.begin(operation_id)
        try:
            if prepared_package is None:
                result = await restore_manager.apply(prepared_restore, engine.dispose)
            else:
                if package_manager is None:
                    raise RuntimeError('备份包管理器未初始化')
                result = await self._install_package_and_apply(
                    package_manager=package_manager, prepared_package=prepared_package,
                    restore_manager=restore_manager, prepared_restore=prepared_restore)
        except (RestoreRolledBackError, RestoreValidationError, BackupPackageValidationError):
            if guard is not None:
                await guard.rollback_verified(operation_id)
            raise
        except RestoreSwitchError as exc:
            # This exact class means the switch never happened. Its unrecoverable
            # subclass deliberately retains the intent and the unavailable latch.
            if type(exc) is RestoreSwitchError and guard is not None:
                await guard.rollback_verified(operation_id)
            raise
        if guard is not None:
            await guard.commit_restored(operation_id)
        return result

    async def _install_package_and_apply(
        self,
        *,
        package_manager: BackupPackageManager,
        prepared_package: PreparedBackupPackage,
        restore_manager: SQLiteRestoreManager,
        prepared_restore: PreparedRestore,
    ) -> RestoreResult:
        """补回包内资产，复检实时目标，再进入 DATA-01 切换状态机。"""

        install_result: AssetInstallResult | None = None
        try:
            install_result = await package_manager.install_assets(
                prepared_package,
                settings.upload_dir_path,
            )
            expected_assets = frozenset(
                asset.path for asset in prepared_package.manifest.assets
            )
            await asyncio.to_thread(
                restore_manager.validate_database,
                prepared_restore.staging_db,
                candidate_upload_root=settings.upload_dir_path,
                expected_asset_paths=expected_assets,
            )
            applied = await restore_manager.apply(
                prepared_restore,
                engine.dispose,
            )
            return replace(
                applied,
                source_sha256=prepared_package.package_sha256,
                backup_format="package_v1",
                restored_asset_count=install_result.restored_count,
                reused_asset_count=install_result.reused_count,
            )
        except BaseException as exc:
            if install_result is not None and install_result.restored_count:
                logger.warning(
                    "包恢复未完成，保留安全的增量附件: operation_id=%s "
                    "restored_assets=%s exception=%s",
                    prepared_package.operation_id,
                    install_result.restored_count,
                    type(exc).__name__,
                )
            raise

    async def _restore_mysql(self, backup_path: Path) -> None:
        """MySQL 还原：通过管道导入（密码经 MYSQL_PWD 环境变量传递）。"""
        cmd = [
            "mysql",
            f"--host={settings.MYSQL_HOST}",
            f"--port={settings.MYSQL_PORT}",
            f"--user={settings.MYSQL_USER}",
            settings.MYSQL_DATABASE,
        ]
        env = _mysql_env()

        def _read() -> str:
            with gzip.open(backup_path, "rt", encoding="utf-8") as f:
                return f.read()

        sql_content = await asyncio.to_thread(_read)

        def _run() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                cmd,
                stdin=subprocess.PIPE,
                input=sql_content,
                text=True,
                capture_output=True,
                timeout=120,
                env=env,
            )

        proc = await asyncio.to_thread(_run)
        if proc.returncode != 0:
            raise BadRequestError(f"MySQL 还原失败: {proc.stderr}")

    # ----------------------------------------------------------------
    # 列表
    # ----------------------------------------------------------------

    async def list_all(self) -> list[Backup]:
        """获取所有备份记录。"""
        async with async_session_factory() as session:
            result = await session.execute(
                select(Backup).order_by(Backup.created_at.desc(), Backup.id.desc())
            )
            return list(result.scalars().all())

    async def get_by_id(self, backup_id: int) -> Backup | None:
        """获取单个备份记录。"""
        async with async_session_factory() as session:
            result = await session.execute(
                select(Backup).where(Backup.id == backup_id)
            )
            return result.scalar_one_or_none()

    async def reconcile(self) -> int:
        """启动时从安全 sidecar 补回因数据库恢复而丢失的目录记录。"""

        root = self._backup_root.resolve(strict=True)
        sidecars = await asyncio.to_thread(
            lambda: sorted(root.glob("*.meta.json"), key=lambda path: path.name)
        )
        async with async_session_factory() as session:
            rows = list((await session.scalars(select(Backup))).all())
            known_paths: set[str] = set()
            for row in rows:
                try:
                    known_paths.add(os.path.normcase(str(Path(row.path).resolve())))
                except (OSError, RuntimeError, ValueError):
                    logger.warning(
                        "备份目录记录路径无效，跳过身份匹配: backup_id=%s", row.id
                    )
            imported = 0
            for sidecar in sidecars:
                candidate = await asyncio.to_thread(
                    self._reconcile_candidate, root, sidecar
                )
                if candidate is None:
                    logger.warning(
                        "跳过不安全或损坏的备份完整性记录: filename=%s",
                        sidecar.name,
                    )
                    continue
                archive, metadata = candidate
                identity = os.path.normcase(str(archive))
                if identity in known_paths:
                    continue
                created_at = datetime.fromisoformat(
                    metadata.created_at.replace("Z", "+00:00")
                ).astimezone(timezone.utc).replace(tzinfo=None)
                session.add(
                    Backup(
                        path=str(archive),
                        size_kb=int(metadata.size_bytes / 1024),
                        note=metadata.note[:500],
                        created_at=created_at,
                    )
                )
                known_paths.add(identity)
                imported += 1
            if imported:
                await session.commit()

        for row in rows:
            await asyncio.to_thread(self._ensure_legacy_sidecar, row, root)
        if imported:
            logger.info("从完整性记录补回 %s 条备份目录记录", imported)
        return imported

    def _reconcile_candidate(
        self, root: Path, sidecar: Path
    ) -> tuple[Path, BackupIntegrityMetadata] | None:
        suffix = ".meta.json"
        if sidecar.is_symlink() or not sidecar.is_file():
            return None
        name = sidecar.name
        if not name.endswith(suffix):
            return None
        archive_name = name[: -len(suffix)]
        if not archive_name or not archive_name.endswith(
            (self.PACKAGE_EXT, self.BACKUP_EXT)
        ):
            return None
        archive = root / archive_name
        try:
            descriptor = self.describe(Backup(path=str(archive)))
            if descriptor.path.parent != root:
                return None
            metadata = read_metadata(descriptor.path)
            if metadata is None or metadata.verification_state in {"missing", "corrupt"}:
                return None
            if (
                metadata.backup_format != descriptor.backup_format
                or metadata.size_bytes != descriptor.path.stat().st_size
            ):
                return None
            return descriptor.path, metadata
        except (BackupIntegrityError, BackupPackageValidationError, OSError, ValueError, RuntimeError):
            return None

    def _ensure_legacy_sidecar(self, row: Backup, root: Path) -> None:
        try:
            descriptor = self.describe(row)
            if descriptor.path.parent != root:
                return
            sidecar = metadata_path(descriptor.path)
            if sidecar.is_symlink() or read_metadata(descriptor.path) is not None:
                return
            created = row.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            else:
                created = created.astimezone(timezone.utc)
            write_metadata_new(
                descriptor.path,
                BackupIntegrityMetadata(
                    format_version=1,
                    filename=descriptor.filename,
                    sha256=None,
                    size_bytes=descriptor.path.stat().st_size,
                    created_at=created.isoformat().replace("+00:00", "Z"),
                    note=row.note or "",
                    backup_format=descriptor.backup_format,
                    last_verified_at=None,
                    verification_state="unverified",
                ),
            )
        except (BackupIntegrityError, BackupPackageValidationError, OSError, ValueError, RuntimeError):
            logger.warning(
                "历史备份未能生成未校验记录，保留原状: backup_id=%s", row.id
            )

    def describe(self, record: Backup) -> BackupFileDescriptor:
        """在允许目录内解析记录，并按后缀与 magic bytes 识别格式。"""

        backup_root = self._backup_root.resolve(strict=True)
        stored_path = Path(record.path)
        try:
            if stored_path.is_symlink():
                raise OSError("symlink")
            resolved = stored_path.resolve(strict=True)
        except (OSError, ValueError, RuntimeError) as exc:
            raise BackupPackageValidationError(
                "backup file is missing or unsafe"
            ) from exc
        if not resolved.is_relative_to(backup_root) or not resolved.is_file():
            raise BackupPackageValidationError(
                "backup file is outside the configured directory"
            )
        try:
            with resolved.open("rb") as stream:
                magic = stream.read(4)
        except OSError as exc:
            raise BackupPackageValidationError("backup file cannot be read") from exc

        if resolved.name.endswith(self.PACKAGE_EXT) and magic in {
            b"PK\x03\x04",
            b"PK\x05\x06",
            b"PK\x07\x08",
        }:
            backup_format: Literal["package_v1", "legacy_sql_gzip"] = "package_v1"
            includes_assets = True
        elif resolved.name.endswith(self.BACKUP_EXT) and magic[:2] == b"\x1f\x8b":
            backup_format = "legacy_sql_gzip"
            includes_assets = False
        else:
            raise BackupPackageValidationError("unknown or mismatched backup format")
        return BackupFileDescriptor(
            path=resolved,
            filename=resolved.name,
            backup_format=backup_format,
            includes_assets=includes_assets,
        )

    def present(self, record: Backup) -> BackupPresentation:
        """以安全文件名展示失效记录，不让一个坏文件破坏整个列表。"""

        stored = Path(record.path)
        fallback_format: Literal["package_v1", "legacy_sql_gzip"] = (
            "package_v1" if stored.name.endswith(self.PACKAGE_EXT)
            else "legacy_sql_gzip"
        )
        try:
            descriptor = self.describe(record)
        except (BackupPackageValidationError, OSError, ValueError, RuntimeError):
            return BackupPresentation(
                filename=stored.name,
                backup_format=fallback_format,
                includes_assets=False,
                sha256=None,
                verification_state="missing" if not stored.exists() else "corrupt",
            )
        try:
            metadata = read_metadata(descriptor.path)
            if metadata is not None and (
                metadata.size_bytes != descriptor.path.stat().st_size
                or metadata.backup_format != descriptor.backup_format
            ):
                raise BackupIntegrityError("backup metadata identity mismatch")
        except (BackupIntegrityError, OSError):
            return BackupPresentation(
                filename=descriptor.filename,
                backup_format=descriptor.backup_format,
                includes_assets=descriptor.includes_assets,
                sha256=None,
                verification_state="corrupt",
            )
        return BackupPresentation(
            filename=descriptor.filename,
            backup_format=descriptor.backup_format,
            includes_assets=descriptor.includes_assets,
            sha256=metadata.sha256 if metadata is not None else None,
            verification_state=(
                metadata.verification_state if metadata is not None else "unverified"
            ),
        )

    async def _check_restore_identity(self, descriptor: BackupFileDescriptor) -> None:
        """在包预演和维护切换之前检查独立 sidecar 身份。"""

        try:
            metadata = await asyncio.to_thread(read_metadata, descriptor.path)
            if metadata is None:
                return  # 历史备份仍由格式/内容预演校验
            if metadata.backup_format != descriptor.backup_format:
                raise BackupPackageValidationError("backup metadata format mismatch")
            if metadata.verification_state in {"missing", "corrupt"}:
                raise BackupPackageValidationError("backup is marked corrupt or missing")
            if metadata.size_bytes != descriptor.path.stat().st_size:
                raise BackupPackageValidationError("backup size differs from metadata")
            if metadata.sha256 is not None:
                actual = await asyncio.to_thread(hash_file, descriptor.path)
                if actual != metadata.sha256:
                    raise BackupPackageValidationError("backup checksum mismatch")
        except BackupIntegrityError as exc:
            raise BackupPackageValidationError("backup metadata is invalid") from exc

    async def verify(self, backup_id: int) -> BackupIntegrityMetadata:
        """显式复检文件与内容，并持久记录最近一次状态。"""

        record = await self.get_by_id(backup_id)
        if record is None:
            raise NotFoundError(f"备份不存在: id={backup_id}")
        try:
            descriptor = await asyncio.to_thread(self.describe, record)
        except BackupPackageValidationError:
            status = await asyncio.to_thread(self.present, record)
            return await self._record_verification_state(
                record, None, status.verification_state
            )
        try:
            metadata = await asyncio.to_thread(read_metadata, descriptor.path)
        except BackupIntegrityError:
            return self._transient_metadata(record, descriptor, "corrupt")
        try:
            digest = await asyncio.to_thread(hash_file, descriptor.path)
            if metadata is not None and (
                metadata.backup_format != descriptor.backup_format
                or metadata.size_bytes != descriptor.path.stat().st_size
                or (metadata.sha256 is not None and metadata.sha256 != digest)
            ):
                return await self._record_verification_state(
                    record, metadata, "corrupt", descriptor
                )
            if descriptor.backup_format == "package_v1":
                manager = BackupPackageManager(self._package_limits())
                prepared, cancellation = await self._settle_protected(
                    manager.prepare(descriptor.path)
                )
                try:
                    if cancellation is not None:
                        raise cancellation
                finally:
                    await self._settle_protected(manager.discard(prepared))
            else:
                await asyncio.to_thread(self._check_legacy_gzip, descriptor.path)
        except (BackupPackageValidationError, OSError, EOFError, gzip.BadGzipFile):
            return await self._record_verification_state(
                record, metadata, "corrupt", descriptor
            )
        return await self._record_verification_state(
            record, metadata, "verified", descriptor, digest=digest
        )

    @staticmethod
    def _check_legacy_gzip(path: Path) -> None:
        limit = settings.SQLITE_RESTORE_MAX_SQL_MB * 1024 * 1024
        consumed = 0
        with gzip.open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                consumed += len(chunk)
                if consumed > limit:
                    raise BackupPackageValidationError("legacy backup exceeds decompression limit")

    def _transient_metadata(
        self,
        record: Backup,
        descriptor: BackupFileDescriptor,
        state: Literal["missing", "corrupt"],
    ) -> BackupIntegrityMetadata:
        created = record.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        else:
            created = created.astimezone(timezone.utc)
        return BackupIntegrityMetadata(
            format_version=1,
            filename=descriptor.filename,
            sha256=None,
            size_bytes=0,
            created_at=created.isoformat().replace("+00:00", "Z"),
            note=record.note or "",
            backup_format=descriptor.backup_format,
            last_verified_at=None,
            verification_state=state,
        )

    async def _record_verification_state(
        self,
        record: Backup,
        metadata: BackupIntegrityMetadata | None,
        state: Literal["verified", "missing", "corrupt"],
        descriptor: BackupFileDescriptor | None = None,
        *,
        digest: str | None = None,
    ) -> BackupIntegrityMetadata:
        if descriptor is None:
            presentation = await asyncio.to_thread(self.present, record)
            descriptor = BackupFileDescriptor(
                path=Path(record.path),
                filename=presentation.filename,
                backup_format=presentation.backup_format,
                includes_assets=presentation.includes_assets,
            )
        if metadata is None and state == "missing":
            return self._transient_metadata(record, descriptor, state)
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if metadata is None:
            result = BackupIntegrityMetadata(
                format_version=1,
                filename=descriptor.filename,
                sha256=digest if state == "verified" else None,
                size_bytes=descriptor.path.stat().st_size,
                created_at=now,
                note=record.note or "",
                backup_format=descriptor.backup_format,
                last_verified_at=now,
                verification_state=state,
            )
            await asyncio.to_thread(write_metadata_new, descriptor.path, result)
        else:
            result = replace(
                metadata,
                sha256=metadata.sha256 or digest,
                last_verified_at=now,
                verification_state=state,
            )
            await asyncio.to_thread(replace_metadata, descriptor.path, result)
        return result

    async def delete(self, backup_id: int) -> bool:
        """删除备份记录及其文件。

        Args:
            backup_id: 备份 ID。

        Returns:
            是否成功删除。
        """
        async with self._delete_lock:
            async with async_session_factory() as session:
                record = await session.scalar(
                    select(Backup).where(Backup.id == backup_id)
                )
                if record is None:
                    raise NotFoundError(f"备份不存在: id={backup_id}")
                safe_path = await asyncio.to_thread(self._safe_usable_path, record)
                remaining_paths = list(
                    (
                        await session.scalars(
                            select(Backup.path).where(Backup.id != backup_id)
                        )
                    ).all()
                )
                has_other_reference = (
                    safe_path is not None
                    and self._any_path_references(remaining_paths, safe_path)
                )
                if safe_path is not None and not has_other_reference:
                    await asyncio.to_thread(
                        self._verify_identity_before_delete, safe_path
                    )
                await session.delete(record)
                await session.commit()

            if safe_path is None or has_other_reference:
                return True
            async with async_session_factory() as session:
                remaining_paths = list(
                    (await session.scalars(select(Backup.path))).all()
                )
            if self._any_path_references(remaining_paths, safe_path):
                return True
            await asyncio.to_thread(self._unlink_owned_backup, safe_path)
            return True

    def _safe_usable_path(self, record: Backup) -> Path | None:
        """只识别备份根目录内、格式与 sidecar 均无明显冲突的文件。"""

        try:
            descriptor = self.describe(record)
            backup_root = self._backup_root.resolve(strict=True)
            if descriptor.path.parent != backup_root:
                return None
            if metadata_path(descriptor.path).is_symlink():
                return None
            metadata = read_metadata(descriptor.path)
            if metadata is not None and (
                metadata.size_bytes != descriptor.path.stat().st_size
                or metadata.backup_format != descriptor.backup_format
                or metadata.verification_state in {"missing", "corrupt"}
            ):
                return None
            return descriptor.path
        except (BackupPackageValidationError, BackupIntegrityError, OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _any_path_references(paths: list[str], candidate: Path) -> bool:
        target = os.path.normcase(str(candidate))
        for raw in paths:
            try:
                if os.path.normcase(str(Path(raw).resolve())) == target:
                    return True
            except (OSError, RuntimeError, ValueError):
                continue
        return False

    @staticmethod
    def _verify_identity_before_delete(path: Path) -> None:
        metadata = read_metadata(path)
        if metadata is not None and metadata.sha256 is not None:
            if hash_file(path) != metadata.sha256:
                raise ConflictError("备份文件与完整性记录不符，拒绝删除")

    def _unlink_owned_backup(self, path: Path) -> None:
        """提交记录删除后，仅清理仍位于根目录内的普通文件。"""

        root = self._backup_root.resolve(strict=True)
        sidecar = metadata_path(path)
        if (
            path.is_symlink()
            or sidecar.is_symlink()
            or path.parent != root
            or not path.is_file()
        ):
            logger.warning("跳过不安全的备份文件清理: filename=%s", path.name)
            return
        try:
            path.unlink()
            sidecar.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "备份记录已移除但文件清理失败: filename=%s",
                path.name,
                exc_info=True,
            )

    # ----------------------------------------------------------------
    # 工具方法
    # ----------------------------------------------------------------

    def _generate_filename(self) -> str:
        """生成备份文件名。"""
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S%f")
        db_name = settings.MYSQL_DATABASE if settings.DB_TYPE == "mysql" else "question_bank"
        return f"{db_name}_{ts}_{uuid.uuid4().hex}{self.BACKUP_EXT}"

    @staticmethod
    def _generate_package_filename(operation_id: str) -> str:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S%f")
        return f"question_bank_{timestamp}_{operation_id}.qbbackup"


# 全局单例
backup_service = BackupService()


def _mysql_env() -> dict[str, str] | None:
    """构造 MySQL 工具的子进程环境：密码经 MYSQL_PWD 传递，不出现在命令行。"""
    import os

    env = dict(os.environ)
    if settings.MYSQL_PASSWORD:
        env["MYSQL_PWD"] = settings.MYSQL_PASSWORD
    return env
