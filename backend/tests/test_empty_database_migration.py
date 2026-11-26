"""A blank SQLite database must reach the current Alembic head without create_all."""

import asyncio
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401 - register all ORM tables
import app.database as app_database
from app.config import settings
from app.database import Base
from app.services.sqlite_restore import resolve_alembic_head


@pytest.mark.asyncio
async def test_empty_database_upgrades_to_complete_schema(tmp_path, monkeypatch):
    db_path = tmp_path / "new-install.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))

    await asyncio.to_thread(command.upgrade, config, "head")
    await asyncio.to_thread(command.upgrade, config, "head")

    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        revision = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()[0]
        owner_fks = [
            (row[2], row[4])
            for row in connection.execute("PRAGMA foreign_key_list(share_links)")
            if row[3] == "user_id"
        ]
        connection.execute("PRAGMA foreign_keys=ON")
        integrity = connection.execute("PRAGMA foreign_key_check").fetchall()
        for table in Base.metadata.tables.values():
            column_info = {
                row[1]: row for row in connection.execute(f"PRAGMA table_info({table.name})")
            }
            assert column_info.keys() == {column.name for column in table.columns}
            for column in table.columns:
                assert (column_info[column.name][5] > 0) == column.primary_key
                if not column.primary_key:
                    assert (column_info[column.name][3] == 0) == column.nullable
            actual_fks = {
                (row[3], row[2], row[4])
                for row in connection.execute(f"PRAGMA foreign_key_list({table.name})")
            }
            expected_fks = {
                (column.name, fk.column.table.name, fk.column.name)
                for column in table.columns for fk in column.foreign_keys
            }
            assert actual_fks == expected_fks
            actual_indexes = {
                row[1] for row in connection.execute(f"PRAGMA index_list({table.name})")
            }
            assert {index.name for index in table.indexes} <= actual_indexes

    assert {
        "subjects", "tags", "questions", "question_tags", "imports", "backups",
        "users", "share_links", "papers", "practice_sessions", "practice_answers",
        "smart_doc_sessions", "smart_text_drafts",
    } <= tables
    assert revision == resolve_alembic_head(backend / "alembic.ini", settings.database_url)
    assert owner_fks == [("users", "id")]
    assert integrity == []


@pytest.mark.asyncio
async def test_smart_doc_source_migration_preserves_existing_sessions(tmp_path, monkeypatch):
    db_path = tmp_path / "existing-smart-doc.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    await asyncio.to_thread(command.upgrade, config, "e5f7a9b1c3d5")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at) "
            "VALUES (9, 'owner', 'hash', 'user', '2026-09-01')"
        )
        connection.execute(
            "INSERT INTO smart_doc_sessions "
            "(id,user_id,status,questions,image_urls,image_count,created_at,expires_at) "
            "VALUES ('old-session',9,'ready','[]','[]',0,'2026-09-01','2026-10-01')"
        )
    await asyncio.to_thread(command.upgrade, config, "head")
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT id,source_filename,source_format FROM smart_doc_sessions WHERE id='old-session'"
        ).fetchone() == ("old-session", None, None)


@pytest.mark.asyncio
async def test_unversioned_database_is_not_adopted_or_overwritten(tmp_path, monkeypatch):
    db_path = tmp_path / "unversioned.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE sentinel (value TEXT NOT NULL)")
        connection.execute("INSERT INTO sentinel VALUES ('keep-me')")

    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))

    with pytest.raises(RuntimeError, match="manual schema audit"):
        await asyncio.to_thread(command.upgrade, config, "head")

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT value FROM sentinel").fetchone() == ("keep-me",)
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='questions'"
        ).fetchone() is None


@pytest.mark.asyncio
async def test_production_init_db_uses_migrations_on_empty_sqlite(tmp_path, monkeypatch):
    db_path = tmp_path / "production-install.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    app_database.install_sqlite_foreign_keys(engine)
    monkeypatch.setattr(app_database, "engine", engine)
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    monkeypatch.setattr(settings, "APP_ENV", "production")
    try:
        await app_database.init_db()
        with sqlite3.connect(db_path) as connection:
            revision = connection.execute(
                "SELECT version_num FROM alembic_version"
            ).fetchone()[0]
            assert connection.execute(
                "SELECT name FROM sqlite_master WHERE name='practice_answers'"
            ).fetchone() == ("practice_answers",)
        backend = Path(__file__).resolve().parents[1]
        assert revision == resolve_alembic_head(backend / "alembic.ini", settings.database_url)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_versioned_early_schema_upgrade_preserves_question(tmp_path, monkeypatch):
    db_path = tmp_path / "early-revision.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    await asyncio.to_thread(command.upgrade, config, "2c2ba6163dad")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO subjects (id, name, sort, created_at) "
            "VALUES (1, 'early-subject', 0, '2026-01-01')"
        )
        connection.execute(
            "INSERT INTO questions "
            "(id, type, subject_id, difficulty, content, answer, created_at, updated_at) "
            "VALUES (1, 1, 1, 3, 'keep-early-question', '\"A\"', '2026-01-01', '2026-01-01')"
        )

    await asyncio.to_thread(command.upgrade, config, "head")
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT content FROM questions WHERE id=1"
        ).fetchone() == ("keep-early-question",)
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone() == (resolve_alembic_head(backend / "alembic.ini", settings.database_url),)


@pytest.mark.asyncio
async def test_existing_business_table_without_fk_is_not_stamped_head(
    tmp_path, monkeypatch,
):
    db_path = tmp_path / "malformed-business-table.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    await asyncio.to_thread(command.upgrade, config, "b2d4f6a8c0e2")
    with sqlite3.connect(db_path) as connection:
        connection.execute("""
            CREATE TABLE papers (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
                title VARCHAR(200) NOT NULL, description TEXT,
                question_ids_order JSON NOT NULL, total_score FLOAT NOT NULL,
                time_limit_minutes SMALLINT, created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
        """)
        connection.execute(
            "INSERT INTO papers VALUES "
            "(1, 999, 'keep-malformed', NULL, '[]', 0, NULL, '2026-01-01', '2026-01-01')"
        )

    with pytest.raises(RuntimeError, match="manual schema audit"):
        await asyncio.to_thread(command.upgrade, config, "head")

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT title FROM papers WHERE id=1").fetchone() == (
            "keep-malformed",
        )
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "b2d4f6a8c0e2",
        )
