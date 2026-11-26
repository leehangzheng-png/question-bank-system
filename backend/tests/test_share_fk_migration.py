"""A versioned legacy SQLite database must acquire a valid share owner FK."""

import asyncio
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.database import Base


@pytest.mark.asyncio
async def test_published_wrong_owner_target_is_repaired_without_losing_rows(tmp_path, monkeypatch):
    db_path = tmp_path / 'published-a1.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    from app.migration_config import alembic_config
    backend = Path(__file__).resolve().parents[1]
    config = alembic_config(backend / 'alembic.ini')
    await asyncio.to_thread(command.upgrade, config, 'a1f2c3d4e5b6')
    with sqlite3.connect(db_path) as connection:
        owner_fk = [row for row in connection.execute('PRAGMA foreign_key_list(share_links)') if row[3] == 'user_id']
        assert [(row[2], row[4]) for row in owner_fk] == [('users', 'user_id')]
        connection.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES(1,'owner','hash','admin','2026-01-01')")
        connection.execute("INSERT INTO subjects(id,name,sort,created_at) VALUES(1,'subject',0,'2026-01-01')")
        connection.execute('''INSERT INTO questions(id,type,subject_id,difficulty,content,answer,created_at,updated_at)
            VALUES(1,1,1,1,'keep-question','"A"','2026-01-01','2026-01-01')''')
        connection.execute("INSERT INTO share_links(id,user_id,question_id,token,view_count,created_at) VALUES(1,1,1,'keep-token',7,'2026-01-01')")
    await asyncio.to_thread(command.upgrade, config, 'head')
    await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(db_path) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
        assert connection.execute('SELECT user_id,token,view_count FROM share_links').fetchall() == [(1,'keep-token',7)]
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute('UPDATE share_links SET user_id=999')
        connection.execute('DELETE FROM users WHERE id=1')
        assert connection.execute('SELECT user_id,token FROM share_links').fetchone() == (None,'keep-token')


@pytest.mark.asyncio
async def test_legacy_share_link_migration_preserves_rows_and_targets_users_id(
    tmp_path, monkeypatch,
):
    db_path = tmp_path / "legacy-share.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda conn: Base.metadata.create_all(
                conn, tables=[table for table in Base.metadata.sorted_tables
                              if table.name not in {"export_tasks", "export_task_admission", "image_assets", "image_drafts", "image_asset_lock", "analysis_drafts"}]
            )
        )
    await engine.dispose()

    with sqlite3.connect(db_path) as connection:
        # Reconstruct the historical schema, rather than stamp current receipts
        # as an old revision (the new migration correctly refuses that mismatch).
        connection.execute("ALTER TABLE papers DROP COLUMN version")
        connection.execute("DROP INDEX uq_practice_answer_session_question")
        connection.execute("DROP INDEX uq_practice_answer_session_submission")
        connection.execute("ALTER TABLE practice_answers DROP COLUMN submission_id")
        connection.execute("ALTER TABLE practice_answers DROP COLUMN submission_hash")
        connection.execute("ALTER TABLE practice_answers DROP COLUMN result_snapshot")
        connection.execute("ALTER TABLE questions DROP COLUMN image_revision")
        connection.execute("DROP INDEX idx_questions_answer_status")
        connection.execute("ALTER TABLE questions DROP COLUMN answer_status")
        connection.execute("ALTER TABLE questions DROP COLUMN answer_review_original")
        connection.execute("ALTER TABLE smart_doc_sessions DROP COLUMN review_version")
        connection.execute("ALTER TABLE smart_doc_sessions DROP COLUMN review_state")
        connection.execute("DROP TABLE share_links")
        connection.executescript("""
            CREATE TABLE share_links (
                id INTEGER PRIMARY KEY,
                question_id INTEGER NOT NULL REFERENCES questions(id),
                token VARCHAR(32) NOT NULL UNIQUE,
                password_hash VARCHAR(128),
                expires_at DATETIME,
                view_count INTEGER,
                created_at DATETIME NOT NULL
            );
            INSERT INTO subjects (id, name, sort, created_at)
                VALUES (1, 'synthetic', 0, '2026-01-01');
            INSERT INTO questions
                (id, type, subject_id, difficulty, content, answer, created_at, updated_at)
                VALUES (1, 1, 1, 1, 'synthetic question', '"A"', '2026-01-01', '2026-01-01');
            INSERT INTO users (id, username, password_hash, role, created_at)
                VALUES (1, 'synthetic', 'hash', 'admin', '2026-01-01');
            INSERT INTO share_links
                (id, question_id, token, view_count, created_at)
                VALUES (1, 1, 'synthetic-share', 0, '2026-01-01');
            CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);
            INSERT INTO alembic_version VALUES ('74fa8c30ab58');
        """)

    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))

    await asyncio.to_thread(command.upgrade, config, "head")

    with sqlite3.connect(db_path) as connection:
        owner_fks = [
            (row[2], row[4])
            for row in connection.execute("PRAGMA foreign_key_list(share_links)")
            if row[3] == "user_id"
        ]
        token = connection.execute("SELECT token FROM share_links WHERE id=1").fetchone()[0]
        connection.execute("PRAGMA foreign_keys=ON")
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE share_links SET user_id=999 WHERE id=1")
        connection.execute("UPDATE share_links SET user_id=1 WHERE id=1")
        assert connection.execute(
            "SELECT user_id FROM share_links WHERE id=1"
        ).fetchone()[0] == 1
    assert owner_fks == [("users", "id")]
    assert token == "synthetic-share"


@pytest.mark.asyncio
async def test_already_correct_share_owner_fk_is_left_intact(tmp_path, monkeypatch):
    db_path = tmp_path / "already-correct.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda conn: Base.metadata.create_all(
                conn, tables=[table for table in Base.metadata.sorted_tables
                              if table.name not in {"export_tasks", "export_task_admission", "image_assets", "image_drafts", "image_asset_lock", "analysis_drafts"}]
            )
        )
    await engine.dispose()
    with sqlite3.connect(db_path) as connection:
        connection.execute("ALTER TABLE papers DROP COLUMN version")
        connection.execute("DROP INDEX uq_practice_answer_session_question")
        connection.execute("DROP INDEX uq_practice_answer_session_submission")
        connection.execute("ALTER TABLE practice_answers DROP COLUMN submission_id")
        connection.execute("ALTER TABLE practice_answers DROP COLUMN submission_hash")
        connection.execute("ALTER TABLE practice_answers DROP COLUMN result_snapshot")
        connection.execute("ALTER TABLE questions DROP COLUMN image_revision")
        connection.execute("DROP INDEX idx_questions_answer_status")
        connection.execute("ALTER TABLE questions DROP COLUMN answer_status")
        connection.execute("ALTER TABLE questions DROP COLUMN answer_review_original")
        connection.execute("ALTER TABLE smart_doc_sessions DROP COLUMN review_version")
        connection.execute("ALTER TABLE smart_doc_sessions DROP COLUMN review_state")
        connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        connection.execute("INSERT INTO alembic_version VALUES ('a1f2c3d4e5b6')")

    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    await asyncio.to_thread(command.upgrade, config, "head")

    with sqlite3.connect(db_path) as connection:
        owner_fks = [
            (row[2], row[4])
            for row in connection.execute("PRAGMA foreign_key_list(share_links)")
            if row[3] == "user_id"
        ]
    assert owner_fks == [("users", "id")]
