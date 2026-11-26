"""BIZ-02 historical fixtures only; duplicates must never be auto-deleted."""
import asyncio
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config import settings
from app.exceptions import MigrationAuditRequiredError
from app.services.sqlite_restore import SQLiteRestoreManager, RestoreValidationError

HEAD = 'e4f6a8b0c2d3'
QUESTION_INDEX = 'uq_practice_answer_session_question'
SUBMISSION_INDEX = 'uq_practice_answer_session_submission'


async def history(tmp_path, monkeypatch, *, duplicate=False):
    path = tmp_path / 'history.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / 'alembic.ini'))
    config.set_main_option('script_location', str(backend / 'alembic'))
    await asyncio.to_thread(command.upgrade, config, 'b1c3d5e7f9a0')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES(1,'history','hash','user','2026-01-01')")
        db.execute("INSERT INTO subjects(id,name,sort,created_at) VALUES(1,'history',0,'2026-01-01')")
        db.execute("INSERT INTO questions(id,type,subject_id,difficulty,content,answer,answer_status,created_at,updated_at) VALUES(1,3,1,3,'Source','false','confirmed','2026-01-01','2026-01-02')")
        db.execute("INSERT INTO practice_sessions(id,user_id,mode,filters,total_questions,answered_count,correct_count,is_completed,started_at,completed_at) VALUES(1,1,'sequential','{\"_qids\":[1]}',1,1,0,1,'2026-01-03','2026-01-04')")
        db.execute("INSERT INTO practice_answers(id,session_id,question_id,user_answer,is_correct,time_spent_ms,answered_at) VALUES(1,1,1,'true',0,123,'2026-01-03')")
        if duplicate:
            db.execute("INSERT INTO practice_answers(id,session_id,question_id,user_answer,is_correct,time_spent_ms,answered_at) VALUES(2,1,1,'false',1,234,'2026-01-04')")
    return path, config


def snapshot(path):
    with sqlite3.connect(path) as db:
        return (db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall(),
                db.execute('SELECT * FROM practice_answers ORDER BY id').fetchall(),
                db.execute('SELECT * FROM practice_sessions ORDER BY id').fetchall(),
                db.execute('SELECT * FROM alembic_version').fetchall())


@pytest.mark.asyncio
async def test_clean_migration_preserves_history_and_adds_unique_indices(tmp_path, monkeypatch):
    path, config = await history(tmp_path, monkeypatch)
    before = snapshot(path)
    # Isolate receipt downgrade protection from subsequent irreversible revisions.
    await asyncio.to_thread(command.upgrade, config, 'c2d4e6f8a0b1')
    await asyncio.to_thread(command.upgrade, config, 'c2d4e6f8a0b1')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT id,session_id,question_id,user_answer,is_correct,time_spent_ms,answered_at FROM practice_answers').fetchall() == before[1]
        assert db.execute('SELECT * FROM practice_sessions').fetchall() == before[2]
        assert db.execute('SELECT submission_id,submission_hash,result_snapshot FROM practice_answers').fetchall() == [(None,None,None)]
        for name, columns in [(QUESTION_INDEX, ['session_id','question_id']), (SUBMISSION_INDEX, ['session_id','submission_id'])]:
            assert [row[2] for row in db.execute(f'PRAGMA index_info({name})')] == columns
            assert next(row for row in db.execute('PRAGMA index_list(practice_answers)') if row[1] == name)[2] == 1
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    with pytest.raises(RuntimeError, match='lose practice submission receipts'):
        await asyncio.to_thread(command.downgrade, config, 'b1c3d5e7f9a0')


@pytest.mark.asyncio
async def test_duplicate_history_refuses_before_any_schema_or_data_mutation(tmp_path, monkeypatch):
    path, config = await history(tmp_path, monkeypatch, duplicate=True)
    before = snapshot(path)
    with pytest.raises(MigrationAuditRequiredError, match='session=1, question=1, count=2'):
        await asyncio.to_thread(command.upgrade, config, 'head')
    assert snapshot(path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('column', ['submission_id','submission_hash','result_snapshot'])
async def test_partial_receipt_schema_requires_audit_without_mutation(tmp_path, monkeypatch, column):
    path, config = await history(tmp_path, monkeypatch)
    with sqlite3.connect(path) as db:
        db.execute(f'ALTER TABLE practice_answers ADD COLUMN {column} TEXT')
    before = snapshot(path)
    with pytest.raises(MigrationAuditRequiredError, match='manual audit'):
        await asyncio.to_thread(command.upgrade, config, 'head')
    assert snapshot(path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('name', [QUESTION_INDEX, SUBMISSION_INDEX])
async def test_restore_refuses_head_stamp_without_practice_unique_index(tmp_path, monkeypatch, name):
    path, config = await history(tmp_path, monkeypatch)
    await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(path) as db:
        db.execute(f'DROP INDEX {name}')
    (tmp_path / 'uploads').mkdir()
    manager = SQLiteRestoreManager(live_db=path, upload_root=tmp_path/'uploads',
        backup_root=tmp_path/'backups', expected_revision=HEAD, max_sql_bytes=1024**2)
    with pytest.raises(RestoreValidationError, match='练习作答唯一索引'):
        await asyncio.to_thread(manager.validate_database, path)


@pytest.mark.asyncio
@pytest.mark.parametrize('environment', ['development','test','production'])
async def test_audit_failure_never_falls_back_to_create_all(tmp_path, monkeypatch, environment):
    import app.database as database
    path, config = await history(tmp_path, monkeypatch, duplicate=True)
    from sqlalchemy.ext.asyncio import create_async_engine
    engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
    database.install_sqlite_foreign_keys(engine)
    monkeypatch.setattr(database, 'engine', engine)
    monkeypatch.setattr(settings, 'APP_ENV', environment)
    before = snapshot(path)
    try:
        with pytest.raises(MigrationAuditRequiredError):
            await database.init_db()
        assert snapshot(path) == before
    finally:
        await engine.dispose()
