"""SQLite 备份的隔离预演与安全切换基础设施。"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import uuid
from collections.abc import Awaitable, Callable, Collection
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from app.migration_config import alembic_config
from app.exceptions import MigrationAuditRequiredError
from alembic.script import ScriptDirectory

from app.services.backup_package import (
    BackupPackageValidationError,
    validate_asset_path,
)
from app.services.schema_readiness import require_sqlite_constraints


logger = logging.getLogger(__name__)


REQUIRED_TABLE_COLUMNS = {
    "export_task_admission": frozenset({"id"}),
    "export_tasks": frozenset({
        "id", "user_id", "username", "request_id", "request_fingerprint", "kind",
        "status", "format", "watermark", "parameters", "question_ids", "total_count",
        "processed_count", "phase", "created_at", "started_at", "finished_at", "expires_at",
        "cancel_requested_at", "claim_token", "runtime_generation", "error_code", "error_message",
        "result_relative_name", "result_filename", "result_content_type", "result_size_bytes", "result_sha256",
    }),
    "alembic_version": frozenset({"version_num"}),
    "users": frozenset({"id", "username", "password_hash", "role", "created_at"}),
    "subjects": frozenset({"id", "name", "parent_id", "sort", "created_at"}),
    "tags": frozenset({"id", "name", "created_at"}),
    "questions": frozenset(
        {
            "id", "type", "subject_id", "difficulty", "content", "options",
            "answer", "explanation", "images", "content_hash", "created_at",
            "updated_at",
        }
    ),
    "question_tags": frozenset({"question_id", "tag_id"}),
    "imports": frozenset(
        {
            "id", "filename", "format", "total_count", "success_count",
            "fail_count", "backup_path", "created_at", "smart_doc_session_id",
            "smart_text_draft_id", "owner_id", "source_digest", "source_kind",
            "backup_id", "duplicates_skipped", "errors",
        }
    ),
    "backups": frozenset({"id", "path", "size_kb", "note", "created_at"}),
    "papers": frozenset(
        {
            "id", "user_id", "title", "description", "question_ids_order",
            "total_score", "time_limit_minutes", "created_at", "updated_at", "version",
        }
    ),
    "share_links": frozenset(
        {
            "id", "user_id", "question_id", "token", "password_hash",
            "expires_at", "view_count", "created_at",
        }
    ),
    "practice_sessions": frozenset(
        {
            "id", "user_id", "mode", "filters", "total_questions",
            "answered_count", "correct_count", "is_completed", "started_at",
            "completed_at",
        }
    ),
    "practice_answers": frozenset(
        {
            "id", "session_id", "question_id", "user_answer", "is_correct",
            "time_spent_ms", "answered_at", "submission_id", "submission_hash", "result_snapshot",
        }
    ),
    "smart_doc_sessions": frozenset(
        {
            "id", "user_id", "status", "questions", "image_urls",
            "image_count", "created_at", "expires_at", "lease_until",
            "claim_id", "selected_indices", "subject_id", "tag_ids",
            "source_digest",
        }
    ),
    "smart_text_drafts": frozenset({"id", "source_digest"}),
    "wrong_book_items": frozenset({"id", "user_id", "question_id", "created_at"}),
}
REQUIRED_TABLE_COLUMNS.update({
    'image_drafts': frozenset({'id','user_id','question_id','base_updated_at','base_revision','status','created_at','expires_at'}),
    'image_assets': frozenset({'path','user_id','draft_id','status','lease_until','created_at','attempts','last_error'}),
    'image_asset_lock': frozenset({'id','version'}),
})
REQUIRED_TABLE_COLUMNS["questions"] |= {"image_revision", "answer_status", "answer_review_original"}
REQUIRED_TABLE_COLUMNS["import_batches"] = frozenset({
    "id", "user_id", "username", "request_id", "request_fingerprint", "status",
    "corpus_root", "source_version_policy", "dedup_scope", "duplicate_policy", "subject_id",
    "tag_ids", "total_items", "succeeded_items", "skipped_items", "failed_items",
    "questions_expected", "questions_imported", "questions_skipped", "budget_snapshot",
    "runtime_generation", "claim_token", "lease_until", "created_at", "started_at",
    "finished_at", "error_code", "auto_review",
    # c4e6a8b0d2f4：科目路由表。与 row_skip_codes 同一口径——当前应用需要的列就进必需集合，
    # 缺它的库（老备份）在恢复校验这一步被挡住，而不是启动后跑批时才炸。
    "subject_map",
    # d5f7a9c1e3b2：答案未知的行是否也入库（待补题）。缺它的老库在恢复校验被挡住。
    "import_unknown_answers",
})
REQUIRED_TABLE_COLUMNS["import_batch_items"] = frozenset({
    "batch_id", "ordinal", "rel_path", "abs_path", "sha256", "size_bytes", "container",
    "status", "skip_reason", "skip_code", "policy_decision", "paired_with",
    "preview_questions", "imported_questions", "skipped_questions", "unknown_answer_rows",
    "blocked_rows", "numbering_markers", "split_blocks", "elapsed_sec", "row_skip_codes",
    "session_id",
    "import_record_id", "backup_id", "error_code", "error_message",
    # c4e6a8b0d2f4：逐件科目归属（路由结果的历史事实）
    "subject_id",
})
# f7c1d3e5a9b2 / b2d4f6a8c0e1：收藏夹、夹内收藏项、公开分享链接。
# 漏登记时缺表的库会报 ready，直到用户点开收藏夹才炸——这里按「应用真的会读」登记。
REQUIRED_TABLE_COLUMNS["favorite_folders"] = frozenset({
    "id", "user_id", "name", "note", "sort", "created_at", "updated_at",
})
REQUIRED_TABLE_COLUMNS["favorite_items"] = frozenset({
    "id", "folder_id", "question_id", "note", "sort", "created_at",
})
REQUIRED_TABLE_COLUMNS["favorite_folder_shares"] = frozenset({
    "id", "user_id", "folder_id", "token", "password_hash", "expires_at",
    "view_count", "created_at", "updated_at",
})
# e6a8b0c2d4f6：难度判档记录（判档行与题目更新同一次请求里读写）。
REQUIRED_TABLE_COLUMNS["question_difficulty_assessments"] = frozenset({
    "id", "question_id", "method", "b", "c", "d", "e", "total", "knowledge_points",
    "k_floor", "level", "stars", "basis", "skipped", "old_difficulty", "source_hash",
    "model", "created_at", "updated_at",
})
# c7e9b1d3f5a7 / c9d1e3f5a7b2：标签合并台账；撤销要读 question_ids 与 source_question_ids。
REQUIRED_TABLE_COLUMNS["tag_merge_logs"] = frozenset({
    "id", "source_tag_id", "source_name", "target_tag_id", "target_name",
    "question_ids", "source_question_ids", "moved_count", "actor_id",
    "created_at", "undone_at",
})
# smart-doc 会话/文本草稿后来补的列（来源文件名与格式、复核状态、领取与过期）。
REQUIRED_TABLE_COLUMNS["smart_doc_sessions"] |= {
    "source_filename", "source_format", "review_state", "review_version",
}
REQUIRED_TABLE_COLUMNS["smart_text_drafts"] |= {
    "user_id", "status", "questions", "version", "confirmation_digest",
    "claim_id", "lease_until", "expires_at", "created_at",
}
REQUIRED_TABLE_COLUMNS["analysis_drafts"] = frozenset({
    "id", "user_id", "request_id", "fingerprint", "snapshots", "results", "receipt",
    "status", "claim_token", "lease_until", "created_at", "expires_at",
})
REQUIRED_TABLES = frozenset(REQUIRED_TABLE_COLUMNS)

_DENIED_PRAGMAS = frozenset(
    {
        "data_store_directory",
        "hard_heap_limit",
        "soft_heap_limit",
        "temp_store_directory",
        "threads",
        "writable_schema",
    }
)


@dataclass(frozen=True)
class RestoreValidationReport:
    """对恢复候选完成的只读一致性检查摘要。"""

    integrity: str
    foreign_key_violations: int
    revision: str
    table_count: int
    asset_count: int


def resolve_alembic_head(ini_path: Path, database_url: str) -> str:
    """读取迁移脚本目录，并要求应用只有一个 Alembic head。"""

    resolved_ini = ini_path.resolve(strict=True)
    config = alembic_config(resolved_ini, database_url)
    heads = ScriptDirectory.from_config(config).get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"恢复要求单一 Alembic head，当前数量: {len(heads)}")
    return heads[0]

@dataclass(frozen=True)
class PreparedRestore:
    """已在独立数据库中预演、尚未接触实时库的恢复候选。"""

    operation_id: str
    staging_db: Path
    source_sha256: str
    sql_bytes: int
    candidate_upload_root: Path
    expected_asset_paths: frozenset[str] | None


class RestoreValidationError(ValueError):
    """备份内容无法作为安全的 SQLite 恢复候选。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class RestoreResult:
    """一次已完成切换的审计友好结果。"""

    operation_id: str
    source_sha256: str
    snapshot_id: str
    validation: RestoreValidationReport
    backup_format: Literal["package_v1", "legacy_sql_gzip"]
    restored_asset_count: int = 0
    reused_asset_count: int = 0
    rolled_back: bool = False


class RestoreSwitchError(RuntimeError):
    """实时数据库未成功切换，或切换后需要报告恢复故障。"""


class RestoreRolledBackError(RestoreSwitchError):
    """候选切换后校验失败，但旧数据库已成功恢复。"""

    def __init__(self, snapshot_path: Path, failed_candidate_path: Path) -> None:
        super().__init__("恢复后校验失败，已回退到原数据库")
        self.snapshot_path = snapshot_path
        self.failed_candidate_path = failed_candidate_path


class RestoreUnrecoverableError(RestoreSwitchError):
    """切换与自动回滚均无法建立可验证的实时数据库。"""

    def __init__(self, snapshot_path: Path, reason: str) -> None:
        super().__init__(f"数据库恢复无法自动回退: {reason}")
        self.snapshot_path = snapshot_path


class SQLiteRestoreManager:
    """在实时库之外准备 SQLite 恢复候选。"""

    _READ_CHUNK_BYTES = 1024 * 1024

    def __init__(
        self,
        *,
        live_db: Path,
        upload_root: Path,
        backup_root: Path,
        expected_revision: str,
        max_sql_bytes: int,
        replace_file: Callable[[Path, Path], None] = os.replace,
    ) -> None:
        self.live_db = live_db.resolve()
        self.upload_root = upload_root.resolve()
        self.backup_root = backup_root.resolve()
        self.expected_revision = expected_revision
        self.max_sql_bytes = max_sql_bytes
        self._replace_file = replace_file

    async def prepare(
        self,
        backup_path: Path,
        *,
        candidate_upload_root: Path | None = None,
        expected_asset_paths: Collection[str] | None = None,
    ) -> PreparedRestore:
        """在线程中预演备份，避免阻塞事件循环。"""

        frozen_root = self._resolve_candidate_upload_root(candidate_upload_root)
        frozen_expected = self._normalize_expected_asset_paths(
            expected_asset_paths
        )
        return await asyncio.to_thread(
            self.prepare_sync,
            backup_path,
            candidate_upload_root=frozen_root,
            expected_asset_paths=frozen_expected,
        )

    async def apply(
        self,
        prepared: PreparedRestore,
        dispose_engine: Callable[[], Awaitable[None]],
    ) -> RestoreResult:
        """完成受取消保护的快照、原子切换与必要时自动回滚。"""

        operation = asyncio.create_task(
            self._apply_protected(prepared, dispose_engine)
        )
        cancellation: asyncio.CancelledError | None = None
        caller_task = asyncio.current_task()
        while True:
            try:
                result = await asyncio.shield(operation)
                break
            except asyncio.CancelledError as exc:
                # 后续 cancel() 也不能取消状态机；持续屏蔽直至切换或回滚收敛。
                cancellation = cancellation or exc
                if caller_task is not None:
                    caller_task.uncancel()
                if operation.done():
                    result = operation.result()
                    break
        if cancellation is not None:
            raise cancellation
        return result

    def discard(self, prepared: PreparedRestore) -> None:
        """清理尚未投入使用且只属于本次操作的暂存库。"""

        self._remove_owned_temp(prepared.staging_db)

    async def _apply_protected(
        self,
        prepared: PreparedRestore,
        dispose_engine: Callable[[], Awaitable[None]],
    ) -> RestoreResult:
        rollback_staging = self.live_db.with_name(
            f".{self.live_db.name}.{prepared.operation_id}.rollback.tmp"
        )
        snapshot_path: Path | None = None
        try:
            await asyncio.to_thread(
                self.validate_database,
                prepared.staging_db,
                candidate_upload_root=prepared.candidate_upload_root,
                expected_asset_paths=prepared.expected_asset_paths,
            )
            snapshot_path = await asyncio.to_thread(
                self._create_snapshot,
                prepared.operation_id,
            )
            await asyncio.to_thread(self.validate_database, snapshot_path)

            try:
                await dispose_engine()
            except Exception as exc:
                raise RestoreSwitchError(
                    "关闭数据库连接失败，原数据库保持不变"
                ) from exc

            await asyncio.to_thread(self._checkpoint_before_switch)
            await asyncio.to_thread(self._require_no_live_sidecars)
            await asyncio.to_thread(
                self._require_same_volume,
                prepared.staging_db,
                self.live_db.parent,
            )
            try:
                await asyncio.to_thread(
                    self._replace_file,
                    prepared.staging_db,
                    self.live_db,
                )
            except OSError as exc:
                raise RestoreSwitchError(
                    "原子切换失败，原数据库保持不变"
                ) from exc

            try:
                validation = await asyncio.to_thread(
                    self.validate_database,
                    self.live_db,
                )
            except Exception as post_switch_error:
                failed_candidate_path = self._failed_candidate_path(
                    prepared.operation_id
                )
                try:
                    await asyncio.to_thread(
                        self._preserve_failed_candidate,
                        failed_candidate_path,
                    )
                    await asyncio.to_thread(
                        shutil.copy2,
                        snapshot_path,
                        rollback_staging,
                    )
                    await asyncio.to_thread(
                        self.validate_database,
                        rollback_staging,
                    )
                    await asyncio.to_thread(
                        self._replace_file,
                        rollback_staging,
                        self.live_db,
                    )
                    await asyncio.to_thread(
                        self.validate_database,
                        self.live_db,
                    )
                except Exception as rollback_error:
                    raise RestoreUnrecoverableError(
                        snapshot_path,
                        type(rollback_error).__name__,
                    ) from rollback_error
                raise RestoreRolledBackError(
                    snapshot_path,
                    failed_candidate_path,
                ) from post_switch_error

            return RestoreResult(
                operation_id=prepared.operation_id,
                source_sha256=prepared.source_sha256,
                snapshot_id=snapshot_path.relative_to(self.backup_root).as_posix(),
                validation=validation,
                backup_format="legacy_sql_gzip",
            )
        finally:
            self._remove_owned_temp(prepared.staging_db)
            self._remove_owned_temp(rollback_staging)

    def prepare_sync(
        self,
        backup_path: Path,
        *,
        candidate_upload_root: Path | None = None,
        expected_asset_paths: Collection[str] | None = None,
    ) -> PreparedRestore:
        """解压受限的 SQL，并仅在实时库同目录的暂存库中执行。"""

        frozen_root = self._resolve_candidate_upload_root(candidate_upload_root)
        frozen_expected = self._normalize_expected_asset_paths(
            expected_asset_paths
        )
        operation_id = uuid.uuid4().hex
        staging_db = self.live_db.with_name(
            f".{self.live_db.name}.{operation_id}.restore.tmp"
        )
        digest = hashlib.sha256()
        chunks: list[bytes] = []
        total = 0
        denied_operations: list[str] = []

        def authorizer(
            action: int,
            arg1: str | None,
            arg2: str | None,
            database_name: str | None,
            trigger_name: str | None,
        ) -> int:
            decision = self._authorize_restore(
                action, arg1, arg2, database_name, trigger_name
            )
            if decision == sqlite3.SQLITE_DENY:
                denied_operations.append(str(arg1 or action))
            return decision

        try:
            staging_db.touch(mode=0o600, exist_ok=False)
            with gzip.open(backup_path, "rb") as source:
                while chunk := source.read(self._READ_CHUNK_BYTES):
                    total += len(chunk)
                    if total > self.max_sql_bytes:
                        raise RestoreValidationError("SQL 超过恢复大小限制")
                    digest.update(chunk)
                    chunks.append(chunk)

            sql = b"".join(chunks).decode("utf-8")
            with closing(sqlite3.connect(staging_db)) as connection:
                connection.set_authorizer(authorizer)
                try:
                    connection.executescript(sql)
                except sqlite3.Error as exc:
                    if denied_operations:
                        raise RestoreValidationError(
                            "备份包含不允许的 SQLite 操作"
                        ) from exc
                    raise

            self.validate_database(
                staging_db,
                candidate_upload_root=frozen_root,
                expected_asset_paths=frozen_expected,
            )

            return PreparedRestore(
                operation_id=operation_id,
                staging_db=staging_db,
                source_sha256=digest.hexdigest(),
                sql_bytes=total,
                candidate_upload_root=frozen_root,
                expected_asset_paths=frozen_expected,
            )
        except RestoreValidationError:
            self._remove_owned_temp(staging_db)
            raise
        except (OSError, UnicodeError, sqlite3.Error) as exc:
            self._remove_owned_temp(staging_db)
            raise RestoreValidationError(
                f"SQLite 备份无法预演: {type(exc).__name__}"
            ) from exc

    def validate_database(
        self,
        db_path: Path,
        *,
        candidate_upload_root: Path | None = None,
        expected_asset_paths: Collection[str] | None = None,
    ) -> RestoreValidationReport:
        """以只读方式验证数据库、迁移版本及其所有图片引用。"""

        frozen_root = self._resolve_candidate_upload_root(candidate_upload_root)
        frozen_expected = self._normalize_expected_asset_paths(
            expected_asset_paths
        )
        try:
            candidate = db_path.resolve(strict=True)
            connection_uri = f"{candidate.as_uri()}?mode=ro"
            with closing(sqlite3.connect(connection_uri, uri=True)) as connection:
                connection.execute("PRAGMA busy_timeout=5000")
                connection.execute("PRAGMA query_only=ON")

                integrity_rows = connection.execute(
                    "PRAGMA integrity_check"
                ).fetchall()
                if integrity_rows != [("ok",)]:
                    raise RestoreValidationError("SQLite 完整性校验失败")

                foreign_key_rows = connection.execute(
                    "PRAGMA foreign_key_check"
                ).fetchall()
                if foreign_key_rows:
                    raise RestoreValidationError(
                        f"SQLite 外键校验失败: {len(foreign_key_rows)} 项"
                    )

                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                missing_tables = REQUIRED_TABLES - tables
                if missing_tables:
                    missing = ", ".join(sorted(missing_tables))
                    raise RestoreValidationError(f"缺少必需数据表: {missing}")

                for table_name, required_columns in REQUIRED_TABLE_COLUMNS.items():
                    actual_columns = {
                        row[1]
                        for row in connection.execute(
                            f'PRAGMA table_info("{table_name}")'
                        ).fetchall()
                    }
                    missing_columns = required_columns - actual_columns
                    if missing_columns:
                        missing = ", ".join(sorted(missing_columns))
                        raise RestoreValidationError(
                            f"数据表 {table_name} 缺少必需字段: {missing}"
                        )

                try:
                    require_sqlite_constraints(connection.execute)
                except MigrationAuditRequiredError as exc:
                    raise RestoreValidationError(str(exc)) from exc

                revisions = connection.execute(
                    "SELECT version_num FROM alembic_version"
                ).fetchall()
                if revisions != [(self.expected_revision,)]:
                    actual = ", ".join(str(row[0]) for row in revisions) or "<空>"
                    raise RestoreValidationError(
                        "数据库迁移版本不匹配: "
                        f"期望 {self.expected_revision}，实际 {actual}"
                    )

                asset_paths = self._validate_asset_references(
                    connection,
                    frozen_root,
                    require_package_paths=frozen_expected is not None,
                )
                if frozen_expected is not None and asset_paths != frozen_expected:
                    database_only = sorted(asset_paths - frozen_expected)
                    manifest_only = sorted(frozen_expected - asset_paths)
                    details: list[str] = []
                    if database_only:
                        details.append(
                            "manifest 未声明: " + ", ".join(database_only)
                        )
                    if manifest_only:
                        details.append(
                            "数据库未引用: " + ", ".join(manifest_only)
                        )
                    raise RestoreValidationError(
                        "候选附件集合不一致: " + "; ".join(details)
                    )
                return RestoreValidationReport(
                    integrity="ok",
                    foreign_key_violations=0,
                    revision=self.expected_revision,
                    table_count=len(tables),
                    asset_count=len(asset_paths),
                )
        except RestoreValidationError:
            raise
        except (OSError, sqlite3.Error) as exc:
            raise RestoreValidationError(
                f"SQLite 候选数据库无法验证: {type(exc).__name__}"
            ) from exc

    def _validate_asset_references(
        self,
        connection: sqlite3.Connection,
        upload_root: Path,
        *,
        require_package_paths: bool,
    ) -> frozenset[str]:
        asset_paths: set[str] = set()
        for question_id, raw_images in connection.execute(
            "SELECT id, images FROM questions WHERE images IS NOT NULL"
        ):
            try:
                images = json.loads(raw_images)
            except (TypeError, json.JSONDecodeError) as exc:
                raise RestoreValidationError(
                    f"题目 {question_id} 的图片引用不是有效 JSON"
                ) from exc
            if not isinstance(images, list):
                raise RestoreValidationError(
                    f"题目 {question_id} 的图片引用必须是数组"
                )

            for image in images:
                if not isinstance(image, str) or not image:
                    raise RestoreValidationError(
                        f"题目 {question_id} 的图片引用必须是非空字符串"
                    )
                try:
                    if require_package_paths:
                        package_path = validate_asset_path(image)
                        normalized_path = package_path.as_posix()
                        path_parts = package_path.parts
                    else:
                        relative_path = Path(image)
                        if (
                            relative_path.is_absolute()
                            or ".." in relative_path.parts
                            or "\x00" in image
                        ):
                            raise ValueError
                        normalized_path = relative_path.as_posix()
                        path_parts = relative_path.parts
                except (BackupPackageValidationError, ValueError):
                    raise RestoreValidationError(
                        f"题目 {question_id} 的图片引用不是安全相对路径"
                    ) from None
                if normalized_path in asset_paths:
                    continue
                try:
                    candidate = upload_root
                    for part in path_parts:
                        candidate = candidate / part
                        if candidate.is_symlink():
                            raise RestoreValidationError(
                                f"题目 {question_id} 的图片引用越界或不是文件"
                            )
                    resolved = candidate.resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    raise RestoreValidationError(
                        f"题目 {question_id} 的图片引用不存在"
                    ) from exc
                if not resolved.is_relative_to(upload_root) or not resolved.is_file():
                    raise RestoreValidationError(
                        f"题目 {question_id} 的图片引用越界或不是文件"
                    )
                asset_paths.add(normalized_path)
        return frozenset(asset_paths)

    def _resolve_candidate_upload_root(
        self,
        candidate_upload_root: Path | None,
    ) -> Path:
        root = self.upload_root if candidate_upload_root is None else Path(
            candidate_upload_root
        )
        try:
            resolved = root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RestoreValidationError("图片引用根目录不存在") from exc
        if not resolved.is_dir():
            raise RestoreValidationError("图片引用根目录不是目录")
        return resolved

    @staticmethod
    def _normalize_expected_asset_paths(
        expected_asset_paths: Collection[str] | None,
    ) -> frozenset[str] | None:
        if expected_asset_paths is None:
            return None
        if isinstance(expected_asset_paths, (str, bytes)):
            raise RestoreValidationError("预期附件路径集合无效")
        normalized: set[str] = set()
        try:
            for value in expected_asset_paths:
                normalized.add(validate_asset_path(value).as_posix())
        except BackupPackageValidationError as exc:
            raise RestoreValidationError(
                "预期附件路径不是安全相对路径"
            ) from exc
        return frozenset(normalized)

    def _create_snapshot(self, operation_id: str) -> Path:
        snapshot_dir = self.backup_root / "pre-restore"
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        created_at = datetime.now(timezone.utc)
        snapshot_name = f"{created_at.strftime('%Y%m%dT%H%M%S%fZ')}_{operation_id}.db"
        snapshot_path = snapshot_dir / snapshot_name
        snapshot_temp = snapshot_dir / f".{snapshot_name}.snapshot.tmp"
        if snapshot_path.exists() or snapshot_temp.exists():
            raise RestoreSwitchError("恢复前快照名称冲突，原数据库保持不变")

        source_uri = f"{self.live_db.resolve(strict=True).as_uri()}?mode=ro"
        try:
            snapshot_temp.touch(mode=0o600, exist_ok=False)
            with closing(
                sqlite3.connect(source_uri, uri=True)
            ) as source, closing(sqlite3.connect(snapshot_temp)) as destination:
                source.backup(destination)
                # A backup of a WAL database inherits its journal mode. Publish
                # a self-contained snapshot that can be safely copied for rollback.
                if destination.execute('PRAGMA journal_mode=DELETE').fetchone() != ('delete',):
                    raise RestoreSwitchError('恢复前快照不能退出 WAL 模式')
            self.validate_database(snapshot_temp)
            snapshot_sha256 = self._sha256_file(snapshot_temp)
            os.replace(snapshot_temp, snapshot_path)
        except RestoreValidationError as exc:
            self._remove_owned_temp(snapshot_temp)
            raise RestoreSwitchError(
                "恢复前快照校验失败，原数据库保持不变"
            ) from exc
        except (OSError, sqlite3.Error) as exc:
            self._remove_owned_temp(snapshot_temp)
            raise RestoreSwitchError(
                "创建恢复前快照失败，原数据库保持不变"
            ) from exc
        logger.info(
            "恢复前快照已发布: snapshot_id=%s created_at=%s sha256=%s",
            snapshot_path.relative_to(self.backup_root).as_posix(),
            created_at.isoformat(),
            snapshot_sha256,
        )
        return snapshot_path

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def _failed_candidate_path(self, operation_id: str) -> Path:
        destination_dir = self.backup_root / "failed-restore"
        destination_dir.mkdir(parents=True, exist_ok=True)
        return destination_dir / f"{operation_id}.db"

    def _preserve_failed_candidate(self, destination: Path) -> None:
        if destination.exists():
            raise FileExistsError(destination)
        shutil.copy2(self.live_db, destination)

    def _checkpoint_before_switch(self) -> None:
        """Let SQLite close its own sidecars; never unlink an unproven WAL."""
        with self.live_db.open('rb') as stream:
            header = stream.read(20)
        if header[18:20] != b'\x02\x02':
            self._require_no_live_sidecars()
            return
        uri = f'{self.live_db.resolve(strict=True).as_uri()}?mode=rw'
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
                checkpoint = connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if checkpoint is None or checkpoint[0] != 0:
                    raise RestoreSwitchError('SQLite WAL 未排空，原数据库保持不变')
                if connection.execute('PRAGMA journal_mode=DELETE').fetchone() != ('delete',):
                    raise RestoreSwitchError('SQLite 仍有连接占用，原数据库保持不变')
        except (sqlite3.Error, OSError) as exc:
            raise RestoreSwitchError('SQLite 旁路日志无法安全排空，原数据库保持不变') from exc

    def _require_no_live_sidecars(self) -> None:
        sidecars = [
            Path(f"{self.live_db}{suffix}")
            for suffix in ("-wal", "-shm", "-journal")
        ]
        if any(path.exists() for path in sidecars):
            raise RestoreSwitchError(
                "SQLite 旁路日志仍存在，原数据库保持不变"
            )

    @staticmethod
    def _require_same_volume(source: Path, destination_dir: Path) -> None:
        if os.stat(source).st_dev != os.stat(destination_dir).st_dev:
            raise RestoreSwitchError("恢复候选与实时数据库不在同一卷，无法原子切换")

    @staticmethod
    def _remove_owned_temp(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("无法清理恢复操作临时文件: %s", path, exc_info=True)

    @staticmethod
    def _authorize_restore(
        action: int,
        arg1: str | None,
        arg2: str | None,
        database_name: str | None,
        trigger_name: str | None,
    ) -> int:
        del database_name, trigger_name
        if action in {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA and str(arg1).lower() in _DENIED_PRAGMAS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and str(arg2).lower() == "load_extension":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
