"""Only copied historical structures and temporary SQLite databases are migrated."""
import asyncio
from pathlib import Path
import sqlite3

import pytest
from alembic import command
from alembic.config import Config

from app.config import settings
from app.services.sqlite_restore import SQLiteRestoreManager, RestoreValidationError


async def old_database(tmp_path, monkeypatch):
    path = tmp_path / 'old-imports.db'
    monkeypatch.setattr(settings,'DB_TYPE','sqlite')
    monkeypatch.setattr(settings,'SQLITE_PATH',str(path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend/'alembic.ini'))
    config.set_main_option('script_location',str(backend/'alembic'))
    await asyncio.to_thread(command.upgrade,config,'c9d1e3f5a7b9')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO backups (id,path,size_kb,note,created_at) VALUES (17,'private/old.zip',1,'old','2026-01-01')")
        db.execute("INSERT INTO imports (id,filename,format,total_count,success_count,fail_count,backup_path,created_at) VALUES (1,'original.csv','csv',3,2,1,'private/old.zip','2026-01-01')")
    return path, config


@pytest.mark.asyncio
async def test_audit_upgrade_preserves_old_rows_and_only_backfills_known_backup(tmp_path, monkeypatch):
    path, config = await old_database(tmp_path,monkeypatch)
    with sqlite3.connect(path) as db:
        before = db.execute('SELECT id,filename,format,total_count,success_count,fail_count,backup_path,created_at FROM imports').fetchall()
    # Exercise this revision independently of later, non-reversible migrations.
    await asyncio.to_thread(command.upgrade,config,'a0b2c4d6e8f0')
    await asyncio.to_thread(command.upgrade,config,'a0b2c4d6e8f0')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT id,filename,format,total_count,success_count,fail_count,backup_path,created_at FROM imports').fetchall() == before
        assert db.execute('SELECT owner_id,source_digest,source_kind,backup_id,duplicates_skipped,errors FROM imports').fetchall() == [(None,None,None,17,None,None)]
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('a0b2c4d6e8f0',)
    with pytest.raises(RuntimeError,match='lose import provenance'):
        await asyncio.to_thread(command.downgrade,config,'c9d1e3f5a7b9')


@pytest.mark.asyncio
async def test_matching_preexisting_nullable_columns_are_adopted_without_overwrite(tmp_path, monkeypatch):
    path, config = await old_database(tmp_path,monkeypatch)
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE imports ADD COLUMN source_digest VARCHAR(64)')
        db.execute("UPDATE imports SET source_digest=?",('a'*64,))
    await asyncio.to_thread(command.upgrade,config,'head')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT source_digest FROM imports').fetchone() == ('a'*64,)


@pytest.mark.asyncio
async def test_ambiguous_backup_path_keeps_historical_backup_id_unknown(tmp_path,monkeypatch):
    path, config = await old_database(tmp_path,monkeypatch)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO backups (id,path,size_kb,note,created_at) VALUES (18,'private/old.zip',1,'other','2026-01-01')")
    await asyncio.to_thread(command.upgrade,config,'head')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT backup_id FROM imports').fetchone() == (None,)


@pytest.mark.asyncio
@pytest.mark.parametrize('column', ['source_digest INTEGER', 'source_digest VARCHAR(32)', "source_digest VARCHAR(64) NOT NULL DEFAULT ''"])
async def test_incompatible_existing_column_refuses_before_any_schema_mutation(tmp_path,monkeypatch,column):
    path, config = await old_database(tmp_path,monkeypatch)
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE smart_text_drafts ADD COLUMN '+column)
        before = db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()
    with pytest.raises(RuntimeError,match='manual schema audit'):
        await asyncio.to_thread(command.upgrade,config,'head')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall() == before
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('c9d1e3f5a7b9',)
        assert db.execute('SELECT filename FROM imports').fetchone() == ('original.csv',)


@pytest.mark.asyncio
@pytest.mark.parametrize('table,column',[('imports','owner_id'),('smart_doc_sessions','source_digest'),('smart_text_drafts','source_digest')])
async def test_restore_rejects_head_stamped_database_missing_audit_columns(tmp_path,monkeypatch,table,column):
    path, config = await old_database(tmp_path,monkeypatch)
    await asyncio.to_thread(command.upgrade,config,'head')
    with sqlite3.connect(path) as db:
        db.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
    manager = SQLiteRestoreManager(live_db=path, upload_root=tmp_path/'uploads',backup_root=tmp_path/'backups',
        expected_revision='b1c3d5e7f9a0',max_sql_bytes=1024**2)
    with pytest.raises(RestoreValidationError):
        await asyncio.to_thread(manager.validate_database,path)
