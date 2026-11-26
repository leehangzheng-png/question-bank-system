"""SQLite 安全恢复的隔离单元测试。"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from app.services.sqlite_restore import (
    RestoreRolledBackError,
    RestoreSwitchError,
    RestoreValidationError,
    SQLiteRestoreManager,
)


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def write_gzip(path: Path, sql: str) -> Path:
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        stream.write(sql)
    return path


def make_manager(
    tmp_path: Path,
    *,
    max_sql_bytes: int = 1024 * 1024,
    expected_revision: str = "head123",
) -> SQLiteRestoreManager:
    live_db = tmp_path / "live" / "question_bank.db"
    live_db.parent.mkdir(parents=True, exist_ok=True)
    initial_db = make_candidate_db(
        tmp_path,
        revision=expected_revision,
        marker="old",
    )
    shutil.copyfile(initial_db, live_db)
    upload_root = tmp_path / "uploads"
    backup_root = tmp_path / "backups"
    upload_root.mkdir(exist_ok=True)
    backup_root.mkdir(exist_ok=True)
    return SQLiteRestoreManager(
        live_db=live_db,
        upload_root=upload_root,
        backup_root=backup_root,
        expected_revision=expected_revision,
        max_sql_bytes=max_sql_bytes,
    )


def make_candidate_db(
    tmp_path: Path,
    *,
    revision: str,
    images: list[object] | None = None,
    marker: str = "new",
    omit_table: str | None = None,
    invalid_foreign_key: bool = False,
) -> Path:
    path = tmp_path / f"candidate-{uuid.uuid4().hex}.db"
    definitions = {
        "alembic_version": "CREATE TABLE alembic_version(version_num TEXT NOT NULL)",
        "users": (
            "CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, "
            "password_hash TEXT, role TEXT, created_at DATETIME)"
        ),
        "subjects": (
            "CREATE TABLE subjects(id INTEGER PRIMARY KEY, name TEXT, "
            "parent_id INTEGER, sort INTEGER, created_at DATETIME)"
        ),
        "tags": "CREATE TABLE tags(id INTEGER PRIMARY KEY, name TEXT UNIQUE, created_at DATETIME)",
        "questions": (
            "CREATE TABLE questions(image_revision INTEGER DEFAULT 0,"
            "id INTEGER PRIMARY KEY, type INTEGER, subject_id INTEGER, "
            "difficulty INTEGER, content TEXT, options JSON, answer JSON, "
            "answer_status VARCHAR(12) DEFAULT 'unknown', answer_review_original JSON, "
            "explanation TEXT, images JSON, content_hash TEXT, "
            "created_at DATETIME, updated_at DATETIME, "
            "FOREIGN KEY(subject_id) REFERENCES subjects(id))"
        ),
        "question_tags": (
            "CREATE TABLE question_tags(question_id INTEGER, tag_id INTEGER)"
        ),
        # 收藏、判档、标签合并台账：当前 schema 的业务表，恢复候选缺了就应被拒绝。
        "favorite_folders": (
            "CREATE TABLE favorite_folders(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
            "name VARCHAR(50) NOT NULL, note TEXT, sort INTEGER NOT NULL DEFAULT 0, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        ),
        "favorite_items": (
            "CREATE TABLE favorite_items(id INTEGER PRIMARY KEY, folder_id INTEGER NOT NULL, "
            "question_id INTEGER NOT NULL, note TEXT, sort INTEGER NOT NULL DEFAULT 0, "
            "created_at DATETIME NOT NULL)"
        ),
        "favorite_folder_shares": (
            "CREATE TABLE favorite_folder_shares(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
            "folder_id INTEGER NOT NULL, token VARCHAR(32) NOT NULL, password_hash VARCHAR(128), "
            "expires_at DATETIME, view_count INTEGER NOT NULL DEFAULT 0, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        ),
        "question_difficulty_assessments": (
            "CREATE TABLE question_difficulty_assessments(id INTEGER PRIMARY KEY, "
            "question_id INTEGER NOT NULL UNIQUE, method VARCHAR(32) NOT NULL, b INTEGER, c INTEGER, "
            "d INTEGER, e INTEGER, total INTEGER, knowledge_points INTEGER, k_floor VARCHAR(2), "
            "level VARCHAR(8), stars INTEGER, basis TEXT, skipped VARCHAR(200), old_difficulty INTEGER, "
            "source_hash VARCHAR(64), model VARCHAR(64), created_at DATETIME NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        ),
        "tag_merge_logs": (
            "CREATE TABLE tag_merge_logs(id INTEGER PRIMARY KEY, source_tag_id INTEGER NOT NULL, "
            "source_name VARCHAR(50) NOT NULL, target_tag_id INTEGER NOT NULL, "
            "target_name VARCHAR(50) NOT NULL, question_ids TEXT NOT NULL DEFAULT '[]', "
            "source_question_ids TEXT NOT NULL DEFAULT '[]', moved_count INTEGER NOT NULL DEFAULT 0, "
            "actor_id INTEGER, created_at DATETIME NOT NULL, undone_at DATETIME)"
        ),
        "imports": (
            "CREATE TABLE imports(id INTEGER PRIMARY KEY, filename TEXT, format TEXT, "
            "total_count INTEGER, success_count INTEGER, fail_count INTEGER, "
            "backup_path TEXT, created_at DATETIME, smart_doc_session_id TEXT, "
            "smart_text_draft_id TEXT, owner_id INTEGER, source_digest TEXT, source_kind TEXT, "
            "backup_id INTEGER, duplicates_skipped INTEGER, errors JSON)"
        ),
        "backups": (
            "CREATE TABLE backups(id INTEGER PRIMARY KEY, path TEXT, size_kb INTEGER, "
            "note TEXT, created_at DATETIME)"
        ),
        "papers": (
            "CREATE TABLE papers(id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, "
            "description TEXT, question_ids_order JSON, total_score REAL, "
            "time_limit_minutes INTEGER, created_at DATETIME, updated_at DATETIME, version INTEGER NOT NULL DEFAULT 1)"
        ),
        "share_links": (
            "CREATE TABLE share_links(id INTEGER PRIMARY KEY, user_id INTEGER, "
            "question_id INTEGER, token TEXT, password_hash TEXT, expires_at DATETIME, "
            "view_count INTEGER, created_at DATETIME, "
            "FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL)"
        ),
        "practice_sessions": (
            "CREATE TABLE practice_sessions(id INTEGER PRIMARY KEY, user_id INTEGER, "
            "mode TEXT, filters JSON, total_questions INTEGER, answered_count INTEGER, "
            "correct_count INTEGER, is_completed INTEGER, started_at DATETIME, "
            "completed_at DATETIME)"
        ),
        "practice_answers": (
            "CREATE TABLE practice_answers(id INTEGER PRIMARY KEY, session_id INTEGER, "
            "question_id INTEGER, user_answer TEXT, is_correct INTEGER, "
            "time_spent_ms INTEGER, answered_at DATETIME, submission_id TEXT, "
            "submission_hash TEXT, result_snapshot JSON)"
        ),
        "wrong_book_items": (
            "CREATE TABLE wrong_book_items(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
            "question_id INTEGER NOT NULL, created_at DATETIME NOT NULL, "
            "UNIQUE(user_id, question_id))"
        ),
        "smart_doc_sessions": (
            "CREATE TABLE smart_doc_sessions(id TEXT PRIMARY KEY, user_id INTEGER, "
            "status TEXT, questions JSON, image_urls JSON, image_count INTEGER, "
            "created_at DATETIME, expires_at DATETIME, lease_until DATETIME, "
            "claim_id TEXT, selected_indices JSON, subject_id INTEGER, tag_ids JSON, source_digest TEXT, "
            "source_filename TEXT, source_format TEXT, review_state TEXT, review_version INTEGER)"
        ),
        "smart_text_drafts": (
            "CREATE TABLE smart_text_drafts(id TEXT PRIMARY KEY, user_id INTEGER, status TEXT, "
            "questions JSON, image_urls JSON, subject_id INTEGER, tag_ids JSON, source_digest TEXT, "
            "version INTEGER NOT NULL DEFAULT 1, confirmation_digest TEXT, "
            "claim_id TEXT, lease_until DATETIME, created_at DATETIME NOT NULL, "
            "expires_at DATETIME NOT NULL)"
        ),
        "export_tasks": (
            "CREATE TABLE export_tasks(id TEXT PRIMARY KEY, user_id INTEGER, "
            "username TEXT, request_id TEXT, request_fingerprint TEXT, kind TEXT, status TEXT, "
            "format TEXT, watermark INTEGER, parameters JSON, question_ids JSON, "
            "total_count INTEGER, processed_count INTEGER, phase TEXT, "
            "created_at DATETIME, started_at DATETIME, finished_at DATETIME, "
            "expires_at DATETIME, cancel_requested_at DATETIME, claim_token TEXT, "
            "runtime_generation TEXT, error_code TEXT, error_message TEXT, "
            "result_relative_name TEXT, result_filename TEXT, result_content_type TEXT, "
            "result_size_bytes INTEGER, result_sha256 TEXT, "
            "FOREIGN KEY(user_id) REFERENCES users(id))"
        ),
        "export_task_admission": "CREATE TABLE export_task_admission(id INTEGER PRIMARY KEY)",
        "image_drafts": "CREATE TABLE image_drafts(id TEXT PRIMARY KEY,user_id INTEGER,question_id INTEGER,base_updated_at DATETIME,base_revision INTEGER,status TEXT,created_at DATETIME,expires_at DATETIME)",
        "image_assets": "CREATE TABLE image_assets(path TEXT PRIMARY KEY,user_id INTEGER,draft_id TEXT,status TEXT,lease_until DATETIME,created_at DATETIME,attempts INTEGER,last_error TEXT)",
        "image_asset_lock": "CREATE TABLE image_asset_lock(id INTEGER PRIMARY KEY,version INTEGER)",
        "analysis_drafts": "CREATE TABLE analysis_drafts(id INTEGER PRIMARY KEY,user_id INTEGER,request_id TEXT,fingerprint TEXT,snapshots JSON,results JSON,receipt JSON,status TEXT,claim_token TEXT,lease_until DATETIME,created_at DATETIME,expires_at DATETIME,UNIQUE(user_id,request_id))",
        "import_batches": (
            "CREATE TABLE import_batches(id TEXT PRIMARY KEY,user_id INTEGER,username TEXT,"
            "request_id TEXT,request_fingerprint TEXT,status TEXT,corpus_root TEXT,"
            "source_version_policy TEXT,dedup_scope TEXT,duplicate_policy TEXT,subject_id INTEGER,"
            "tag_ids JSON,total_items INTEGER,succeeded_items INTEGER,skipped_items INTEGER,"
            "failed_items INTEGER,questions_expected INTEGER,questions_imported INTEGER,"
            "questions_skipped INTEGER,budget_snapshot JSON,runtime_generation TEXT,"
            "claim_token TEXT,lease_until DATETIME,created_at DATETIME,started_at DATETIME,"
            "finished_at DATETIME,error_code TEXT,auto_review INTEGER DEFAULT 1,"
            "subject_map JSON NOT NULL DEFAULT '{}',"
    "import_unknown_answers BOOLEAN NOT NULL DEFAULT 0,"
            "UNIQUE(user_id,request_id),"
            "FOREIGN KEY(user_id) REFERENCES users(id))"
        ),
        "import_batch_items": (
            "CREATE TABLE import_batch_items(batch_id TEXT,ordinal INTEGER,rel_path TEXT,"
            "abs_path TEXT,sha256 TEXT,size_bytes INTEGER,container TEXT,status TEXT,"
            "skip_reason TEXT,skip_code TEXT,policy_decision TEXT,paired_with TEXT,"
            "preview_questions INTEGER,imported_questions INTEGER,skipped_questions INTEGER,"
            "unknown_answer_rows INTEGER,blocked_rows INTEGER,numbering_markers INTEGER,"
            "split_blocks INTEGER,elapsed_sec REAL,row_skip_codes JSON DEFAULT '{}',session_id TEXT,import_record_id INTEGER,"
            "backup_id TEXT,error_code TEXT,error_message TEXT,subject_id INTEGER,PRIMARY KEY(batch_id,ordinal),"
            "FOREIGN KEY(batch_id) REFERENCES import_batches(id))"
        ),
        "marker": "CREATE TABLE marker(value TEXT NOT NULL)",
    }
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for name, definition in definitions.items():
            if name != omit_table:
                connection.execute(definition)
        if omit_table != "imports":
            connection.execute(
                "CREATE UNIQUE INDEX uq_imports_smart_doc_session_id "
                "ON imports(smart_doc_session_id)"
            )
            connection.execute(
                "CREATE UNIQUE INDEX uq_imports_smart_text_draft_id "
                "ON imports(smart_text_draft_id)"
            )
        if omit_table != "alembic_version":
            connection.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        if omit_table != 'practice_answers':
            connection.execute('CREATE UNIQUE INDEX uq_practice_answer_session_question ON practice_answers(session_id,question_id)')
            connection.execute('CREATE UNIQUE INDEX uq_practice_answer_session_submission ON practice_answers(session_id,submission_id)')
        if omit_table != "questions":
            connection.execute(
                "INSERT INTO questions "
                "(id, subject_id, images) VALUES (1, ?, ?)",
                (
                    999 if invalid_foreign_key else None,
                    None if images is None else json.dumps(images),
                ),
            )
        if omit_table != "marker":
            connection.execute("INSERT INTO marker VALUES (?)", (marker,))
    return path


def dump_candidate(candidate: Path, destination: Path) -> Path:
    with sqlite3.connect(candidate) as connection:
        sql = "\n".join(connection.iterdump())
    return write_gzip(destination, sql)


async def async_noop() -> None:
    return None


def raising_replace(source: Path, destination: Path) -> None:
    raise PermissionError(f"simulated occupied destination: {destination.name}")


def sqlite_value(path: Path, table: str = "marker") -> str:
    if table != "marker":
        raise ValueError("test helper only permits the marker table")
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT value FROM marker").fetchone()[0]


def valid_dump(tmp_path: Path, marker: str = "new") -> Path:
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        marker=marker,
    )
    return dump_candidate(candidate, tmp_path / f"{marker}-{uuid.uuid4().hex}.sql.gz")


def write_asset(root: Path, relative_path: str) -> Path:
    asset = root / Path(relative_path)
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_bytes(PNG_1X1)
    return asset


def test_prepare_rejects_gzip_expansion_over_budget(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, max_sql_bytes=32)
    before = manager.live_db.read_bytes()
    dump = write_gzip(tmp_path / "large.sql.gz", "CREATE TABLE x(v);" * 20)

    with pytest.raises(RestoreValidationError, match="超过恢复大小限制"):
        manager.prepare_sync(dump)

    assert manager.live_db.read_bytes() == before
    assert list(manager.live_db.parent.glob("*.restore.tmp")) == []


@pytest.mark.parametrize(
    "statement",
    [
        "ATTACH DATABASE {outside!r} AS escaped;",
        "VACUUM INTO {outside!r};",
        "PRAGMA writable_schema=ON;",
        "PRAGMA temp_store_directory={outside!r};",
        "PRAGMA data_store_directory={outside!r};",
        "PRAGMA soft_heap_limit=1024;",
        "PRAGMA hard_heap_limit=1024;",
        "PRAGMA threads=1;",
        "SELECT load_extension({outside!r});",
    ],
)
def test_prepare_denies_sql_that_can_escape_staging(
    tmp_path: Path,
    statement: str,
) -> None:
    manager = make_manager(tmp_path)
    outside = tmp_path / "outside.db"
    sql = statement.format(outside=str(outside))
    dump = write_gzip(tmp_path / "unsafe.sql.gz", sql)
    before = manager.live_db.read_bytes()

    with pytest.raises(RestoreValidationError, match="不允许的 SQLite 操作"):
        manager.prepare_sync(dump)

    assert not outside.exists()
    assert manager.live_db.read_bytes() == before
    assert list(manager.live_db.parent.glob("*.restore.tmp")) == []


def test_prepare_builds_isolated_staging_database(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(tmp_path, revision="head123")
    dump = dump_candidate(candidate, tmp_path / "valid.sql.gz")
    with gzip.open(dump, "rb") as stream:
        sql_bytes = stream.read()
    before = manager.live_db.read_bytes()

    prepared = manager.prepare_sync(dump)

    assert prepared.staging_db.parent == manager.live_db.parent
    assert prepared.staging_db != manager.live_db
    assert prepared.sql_bytes == len(sql_bytes)
    assert prepared.source_sha256 == hashlib.sha256(sql_bytes).hexdigest()
    assert manager.live_db.read_bytes() == before
    with sqlite3.connect(prepared.staging_db) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone() == ("new",)


@pytest.mark.asyncio
async def test_prepare_async_uses_same_isolated_behavior(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(tmp_path, revision="head123")
    dump = dump_candidate(candidate, tmp_path / "async.sql.gz")

    prepared = await manager.prepare(dump)

    assert prepared.staging_db.exists()
    assert manager.live_db.exists()


@pytest.mark.parametrize(
    "images",
    [
        ["../outside.png"],
        ["C:/outside.png"],
        ["//server/share/a.png"],
        [123],
        ["q/1/missing.png"],
    ],
)
def test_validate_database_rejects_unsafe_or_missing_assets(
    tmp_path: Path,
    images: list[object],
) -> None:
    manager = make_manager(tmp_path, expected_revision="head123")
    candidate = make_candidate_db(tmp_path, revision="head123", images=images)

    with pytest.raises(RestoreValidationError, match="图片引用"):
        manager.validate_database(candidate)


def test_validate_database_accepts_complete_candidate(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, expected_revision="head123")
    asset = manager.upload_root / "q" / "1" / "diagram.png"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(PNG_1X1)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=["q/1/diagram.png"],
    )

    report = manager.validate_database(candidate)

    assert report.integrity == "ok"
    assert report.foreign_key_violations == 0
    assert report.asset_count == 1
    assert report.revision == "head123"
    # 候选库要跟上当前业务形状：收藏 3 张 + 判档 1 张 + 标签合并台账 1 张是后加的
    assert report.table_count == 29


def test_validate_database_requires_smart_doc_idempotency_index(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(tmp_path, revision="head123")
    with sqlite3.connect(candidate) as connection:
        connection.execute("DROP INDEX uq_imports_smart_doc_session_id")

    with pytest.raises(RestoreValidationError, match="智能文档会话唯一索引"):
        manager.validate_database(candidate)


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [
    "text_missing", "doc_partial", "fk_missing", "fk_action", "fk_target",
    "fk_composite", "fk_duplicate", "fk_mixed_case_duplicate",
])
async def test_schema_drift_after_prepare_never_replaces_live_db(tmp_path: Path, drift: str):
    manager = make_manager(tmp_path)
    prepared = manager.prepare_sync(valid_dump(tmp_path))
    before = manager.live_db.read_bytes()
    with closing(sqlite3.connect(prepared.staging_db)) as db, db:
        if drift == "text_missing":
            db.execute("DROP INDEX uq_imports_smart_text_draft_id")
        elif drift == "doc_partial":
            db.execute("DROP INDEX uq_imports_smart_doc_session_id")
            db.execute("CREATE UNIQUE INDEX partial_doc ON imports(smart_doc_session_id) WHERE id > 0")
        else:
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name='share_links'").fetchone()[0]
            fk = ", FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL"
            assert fk in sql
            replacement = {
                "fk_missing": "",
                "fk_action": fk.replace("SET NULL", "CASCADE"),
                "fk_target": fk.replace("users(id)", "subjects(id)"),
                "fk_composite": ", FOREIGN KEY(user_id, question_id) REFERENCES users(id, username) ON DELETE SET NULL",
                "fk_duplicate": fk + fk,
                "fk_mixed_case_duplicate": fk + fk.replace("user_id", "USER_ID").replace("SET NULL", "CASCADE"),
            }[drift]
            db.execute("CREATE UNIQUE INDEX uq_users_pair ON users(id, username)")
            db.execute("DROP TABLE share_links")
            db.execute(sql.replace(fk, replacement))

    with pytest.raises(RestoreValidationError):
        await manager.apply(prepared, dispose_engine=async_noop)
    assert manager.live_db.read_bytes() == before
    assert not list(manager.backup_root.rglob("*.db"))


def test_prepare_validates_exact_asset_set_against_candidate_root(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    relative_path = "q/1/diagram.png"
    write_asset(candidate_root, relative_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=[relative_path],
    )
    expected_paths = {relative_path}

    prepared = manager.prepare_sync(
        dump_candidate(candidate, tmp_path / "package.sql.gz"),
        candidate_upload_root=candidate_root,
        expected_asset_paths=expected_paths,
    )
    expected_paths.add("q/2/later.png")

    assert prepared.candidate_upload_root == candidate_root.resolve()
    assert prepared.expected_asset_paths == frozenset({relative_path})
    report = manager.validate_database(
        prepared.staging_db,
        candidate_upload_root=prepared.candidate_upload_root,
        expected_asset_paths=prepared.expected_asset_paths,
    )
    assert report.asset_count == 1
    manager.discard(prepared)


@pytest.mark.parametrize(
    ("images", "expected_paths", "mismatch_path"),
    [
        (["q/1/database-only.png"], set(), "q/1/database-only.png"),
        ([], {"q/1/manifest-only.png"}, "q/1/manifest-only.png"),
    ],
)
def test_prepare_rejects_asset_set_mismatch_without_leaking_absolute_paths(
    tmp_path: Path,
    images: list[str],
    expected_paths: set[str],
    mismatch_path: str,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    for relative_path in set(images) | expected_paths:
        write_asset(candidate_root, relative_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=images,
    )

    with pytest.raises(RestoreValidationError) as exc_info:
        manager.prepare_sync(
            dump_candidate(candidate, tmp_path / "mismatch.sql.gz"),
            candidate_upload_root=candidate_root,
            expected_asset_paths=expected_paths,
        )

    assert mismatch_path in exc_info.value.reason
    assert str(candidate_root.resolve()) not in exc_info.value.reason
    assert list(manager.live_db.parent.glob("*.restore.tmp")) == []


def test_validate_database_counts_repeated_asset_references_once(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    relative_path = "q/shared/diagram.png"
    write_asset(candidate_root, relative_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=[relative_path, relative_path],
    )
    with sqlite3.connect(candidate) as connection:
        connection.execute(
            "INSERT INTO questions (id, subject_id, images) VALUES (2, NULL, ?)",
            (json.dumps([relative_path]),),
        )

    report = manager.validate_database(
        candidate,
        candidate_upload_root=candidate_root,
        expected_asset_paths={relative_path},
    )

    assert report.asset_count == 1


@pytest.mark.parametrize("invalid_images", [{}, "q/1/a.png", None])
def test_validate_database_rejects_non_array_images_json(
    tmp_path: Path,
    invalid_images: object,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    candidate = make_candidate_db(tmp_path, revision="head123", images=[])
    with sqlite3.connect(candidate) as connection:
        connection.execute(
            "UPDATE questions SET images = ?",
            (json.dumps(invalid_images),),
        )

    with pytest.raises(RestoreValidationError, match="图片引用必须是数组"):
        manager.validate_database(
            candidate,
            candidate_upload_root=candidate_root,
            expected_asset_paths=set(),
        )


def test_validate_database_rejects_unsafe_staged_asset_path(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=["../outside.png"],
    )

    with pytest.raises(RestoreValidationError, match="安全相对路径"):
        manager.validate_database(
            candidate,
            candidate_upload_root=candidate_root,
        )


def test_validate_database_rejects_missing_staged_asset(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=["q/1/missing.png"],
    )

    with pytest.raises(RestoreValidationError, match="图片引用不存在"):
        manager.validate_database(
            candidate,
            candidate_upload_root=candidate_root,
        )


def test_validate_database_rejects_staged_asset_symlink_escape(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG_1X1)
    link = candidate_root / "q" / "1" / "escaped.png"
    link.parent.mkdir(parents=True)
    try:
        os.symlink(outside, link)
    except OSError as exc:
        pytest.skip(f"当前测试账户无法创建符号链接: {exc}")
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=["q/1/escaped.png"],
    )

    with pytest.raises(RestoreValidationError, match="图片引用"):
        manager.validate_database(
            candidate,
            candidate_upload_root=candidate_root,
        )


def test_legacy_prepare_uses_live_root_without_exact_set_check(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path)
    relative_path = "q/1/legacy.png"
    write_asset(manager.upload_root, relative_path)
    write_asset(manager.upload_root, "q/unused/extra.png")
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=[relative_path],
    )

    prepared = manager.prepare_sync(
        dump_candidate(candidate, tmp_path / "legacy.sql.gz")
    )

    assert prepared.candidate_upload_root == manager.upload_root
    assert prepared.expected_asset_paths is None
    manager.discard(prepared)


def test_validate_database_rejects_wrong_revision(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, expected_revision="head123")
    candidate = make_candidate_db(tmp_path, revision="old456")

    with pytest.raises(RestoreValidationError, match="迁移版本"):
        manager.validate_database(candidate)


def test_validate_database_rejects_missing_required_table(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        omit_table="tags",
    )

    with pytest.raises(RestoreValidationError, match="缺少必需数据表"):
        manager.validate_database(candidate)


def test_validate_database_rejects_missing_required_column(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(tmp_path, revision="head123")
    with sqlite3.connect(candidate) as connection:
        connection.execute("ALTER TABLE backups RENAME COLUMN path TO wrong_path")

    with pytest.raises(RestoreValidationError, match="缺少必需字段"):
        manager.validate_database(candidate)


def test_validate_database_rejects_foreign_key_violation(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        invalid_foreign_key=True,
    )

    with pytest.raises(RestoreValidationError, match="外键"):
        manager.validate_database(candidate)


def test_validate_database_rejects_invalid_images_json(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    candidate = make_candidate_db(tmp_path, revision="head123")
    with sqlite3.connect(candidate) as connection:
        connection.execute("UPDATE questions SET images = '{invalid json'")

    with pytest.raises(RestoreValidationError, match="图片引用"):
        manager.validate_database(candidate)


def test_validate_database_rejects_symlink_escape(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG_1X1)
    link = manager.upload_root / "escaped.png"
    try:
        os.symlink(outside, link)
    except OSError as exc:
        pytest.skip(f"当前测试账户无法创建符号链接: {exc}")
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=["escaped.png"],
    )

    with pytest.raises(RestoreValidationError, match="图片引用"):
        manager.validate_database(candidate)


def test_prepare_deletes_staging_when_candidate_validation_fails(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path, expected_revision="head123")
    candidate = make_candidate_db(tmp_path, revision="old456")
    dump = dump_candidate(candidate, tmp_path / "wrong-revision.sql.gz")

    with pytest.raises(RestoreValidationError, match="迁移版本"):
        manager.prepare_sync(dump)

    assert list(manager.live_db.parent.glob("*.restore.tmp")) == []


@pytest.mark.asyncio
async def test_apply_success_keeps_validated_snapshot(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    prepared = manager.prepare_sync(valid_dump(tmp_path, marker="new"))

    result = await manager.apply(prepared, dispose_engine=async_noop)

    assert sqlite_value(manager.live_db) == "new"
    assert result.validation.integrity == "ok"
    assert result.backup_format == "legacy_sql_gzip"
    assert result.restored_asset_count == 0
    assert result.reused_asset_count == 0
    assert result.rolled_back is False
    assert result.snapshot_id.startswith("pre-restore/")
    assert "\\" not in result.snapshot_id
    snapshot = manager.backup_root / Path(result.snapshot_id)
    assert snapshot.exists()
    assert sqlite_value(snapshot) == "old"
    assert list(snapshot.parent.glob("*.snapshot.tmp")) == []


@pytest.mark.asyncio
async def test_apply_initial_validation_uses_prepared_candidate_root(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    relative_path = "q/1/diagram.png"
    staged_asset = write_asset(candidate_root, relative_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=[relative_path],
    )
    prepared = manager.prepare_sync(
        dump_candidate(candidate, tmp_path / "package.sql.gz"),
        candidate_upload_root=candidate_root,
        expected_asset_paths={relative_path},
    )
    write_asset(manager.upload_root, relative_path)
    staged_asset.unlink()

    with pytest.raises(RestoreValidationError, match="图片引用不存在"):
        await manager.apply(prepared, dispose_engine=async_noop)

    assert sqlite_value(manager.live_db) == "old"


@pytest.mark.asyncio
async def test_apply_snapshot_and_post_switch_use_live_root_without_exact_set(
    tmp_path: Path,
) -> None:
    manager = make_manager(tmp_path)
    candidate_root = tmp_path / "package-assets"
    candidate_root.mkdir()
    relative_path = "q/1/diagram.png"
    write_asset(candidate_root, relative_path)
    candidate = make_candidate_db(
        tmp_path,
        revision="head123",
        images=[relative_path],
    )
    prepared = manager.prepare_sync(
        dump_candidate(candidate, tmp_path / "package.sql.gz"),
        candidate_upload_root=candidate_root,
        expected_asset_paths={relative_path},
    )
    write_asset(manager.upload_root, relative_path)
    write_asset(manager.upload_root, "q/unused/live-only.png")

    result = await manager.apply(prepared, dispose_engine=async_noop)

    assert result.validation.asset_count == 1
    assert sqlite_value(manager.live_db) == "new"


@pytest.mark.asyncio
async def test_invalid_snapshot_is_never_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager(tmp_path)
    prepared = manager.prepare_sync(valid_dump(tmp_path, marker="new"))
    real_validate = manager.validate_database

    def reject_snapshot_temp(path: Path, *args, **kwargs):
        if path.name.endswith(".snapshot.tmp"):
            raise RestoreValidationError("simulated invalid snapshot")
        return real_validate(path, *args, **kwargs)

    monkeypatch.setattr(manager, "validate_database", reject_snapshot_temp)

    with pytest.raises(RestoreSwitchError, match="恢复前快照校验失败"):
        await manager.apply(prepared, dispose_engine=async_noop)

    snapshot_dir = manager.backup_root / "pre-restore"
    assert sqlite_value(manager.live_db) == "old"
    assert not snapshot_dir.exists() or list(snapshot_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_replace_failure_preserves_live_database(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, expected_revision="head123")
    manager._replace_file = raising_replace
    before = manager.live_db.read_bytes()
    prepared = manager.prepare_sync(valid_dump(tmp_path))

    with pytest.raises(RestoreSwitchError, match="原数据库保持不变"):
        await manager.apply(prepared, dispose_engine=async_noop)

    assert manager.live_db.read_bytes() == before
    assert sqlite_value(manager.live_db) == "old"


@pytest.mark.asyncio
async def test_live_sqlite_sidecar_prevents_switch(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, expected_revision="head123")
    before = manager.live_db.read_bytes()
    prepared = manager.prepare_sync(valid_dump(tmp_path))

    async def dispose_with_busy_wal() -> None:
        Path(f"{manager.live_db}-wal").write_bytes(b"simulated busy WAL")

    with pytest.raises(RestoreSwitchError, match="旁路日志"):
        await manager.apply(prepared, dispose_engine=dispose_with_busy_wal)

    assert manager.live_db.read_bytes() == before
    assert sqlite_value(manager.live_db) == "old"


@pytest.mark.asyncio
async def test_post_switch_failure_rolls_back_and_keeps_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager(tmp_path)
    prepared = manager.prepare_sync(valid_dump(tmp_path, marker="new"))
    real_validate = manager.validate_database
    injected = False

    def fail_new_live_once(path: Path, *args, **kwargs):
        nonlocal injected
        if (
            not injected
            and path.resolve() == manager.live_db
            and sqlite_value(path) == "new"
        ):
            injected = True
            raise RestoreValidationError("simulated post-switch failure")
        return real_validate(path, *args, **kwargs)

    monkeypatch.setattr(manager, "validate_database", fail_new_live_once)

    with pytest.raises(RestoreRolledBackError) as exc_info:
        await manager.apply(prepared, dispose_engine=async_noop)

    assert sqlite_value(manager.live_db) == "old"
    assert exc_info.value.snapshot_path.exists()
    assert sqlite_value(exc_info.value.snapshot_path) == "old"
    assert exc_info.value.failed_candidate_path.exists()
    assert sqlite_value(exc_info.value.failed_candidate_path) == "new"


@pytest.mark.asyncio
async def test_cancellation_waits_for_atomic_switch_to_reach_valid_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager(tmp_path)
    prepared = manager.prepare_sync(valid_dump(tmp_path, marker="new"))
    replaced = threading.Event()
    post_switch_validation = threading.Event()
    allow_validation = threading.Event()
    real_validate = manager.validate_database

    def blocking_replace(source: Path, destination: Path) -> None:
        os.replace(source, destination)
        replaced.set()

    def blocking_post_switch_validation(path: Path, *args, **kwargs):
        if path.resolve() == manager.live_db and sqlite_value(path) == "new":
            post_switch_validation.set()
            if not allow_validation.wait(timeout=5):
                raise TimeoutError("test did not release post-switch validation")
        return real_validate(path, *args, **kwargs)

    manager._replace_file = blocking_replace
    monkeypatch.setattr(manager, "validate_database", blocking_post_switch_validation)
    task = asyncio.create_task(manager.apply(prepared, dispose_engine=async_noop))
    assert await asyncio.to_thread(replaced.wait, 2)

    task.cancel()
    assert await asyncio.to_thread(post_switch_validation.wait, 2)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    allow_validation.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert sqlite_value(manager.live_db) == "new"
    assert manager.validate_database(manager.live_db).integrity == "ok"