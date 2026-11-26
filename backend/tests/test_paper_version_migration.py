"""BIZ-03 migrations operate on temporary historical databases only."""
import asyncio
import sqlite3
from pathlib import Path
import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.exceptions import MigrationAuditRequiredError
from app.services.sqlite_restore import SQLiteRestoreManager, RestoreValidationError


async def legacy(tmp_path, monkeypatch):
    path = tmp_path / 'legacy-paper.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(path))
    backend = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend / 'alembic.ini'))
    cfg.set_main_option('script_location', str(backend / 'alembic'))
    await asyncio.to_thread(command.upgrade, cfg, 'c2d4e6f8a0b1')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES(1,'owner','hash','user','2026-01-01')")
        db.execute("INSERT INTO papers(id,user_id,title,description,question_ids_order,total_score,time_limit_minutes,created_at,updated_at) VALUES(1,1,'History','Retain','[]',0,NULL,'2026-01-01','2026-01-02')")
    return path, cfg


@pytest.mark.asyncio
async def test_migration_preserves_existing_fields_and_initializes_version(tmp_path, monkeypatch):
    path, cfg = await legacy(tmp_path, monkeypatch)
    with sqlite3.connect(path) as db:
        before = db.execute('SELECT * FROM papers').fetchall()
    await asyncio.to_thread(command.upgrade, cfg, 'd3e5f7a9b1c2')
    await asyncio.to_thread(command.upgrade, cfg, 'd3e5f7a9b1c2')
    with sqlite3.connect(path) as db:
        rows = db.execute('SELECT * FROM papers').fetchall()
        assert [row[:-1] for row in rows] == before
        assert rows[0][-1] == 1
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('d3e5f7a9b1c2',)


@pytest.mark.asyncio
async def test_preexisting_version_requires_audit_without_changes(tmp_path, monkeypatch):
    path, cfg = await legacy(tmp_path, monkeypatch)
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE papers ADD COLUMN version INTEGER DEFAULT 77')
        before = db.execute('SELECT * FROM papers').fetchall()
    with pytest.raises(MigrationAuditRequiredError, match='paper version'):
        await asyncio.to_thread(command.upgrade, cfg, 'd3e5f7a9b1c2')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT * FROM papers').fetchall() == before
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('c2d4e6f8a0b1',)


@pytest.mark.asyncio
async def test_restore_refuses_false_head_stamp_missing_version(tmp_path, monkeypatch):
    path, cfg = await legacy(tmp_path, monkeypatch)
    await asyncio.to_thread(command.upgrade, cfg, 'head')
    (tmp_path / 'uploads').mkdir()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE papers DROP COLUMN version")
    manager = SQLiteRestoreManager(live_db=path, upload_root=tmp_path/'uploads',
        backup_root=tmp_path/'backups', expected_revision='e4f6a8b0c2d3', max_sql_bytes=1024**2)
    with pytest.raises(RestoreValidationError, match='version'):
        manager.validate_database(path)
