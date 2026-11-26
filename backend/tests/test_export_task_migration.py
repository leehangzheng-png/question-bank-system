"""Upgrade existing databases without touching their question data."""
import asyncio
from pathlib import Path
import sqlite3
import pytest
from alembic import command
from alembic.config import Config
from app.config import settings


@pytest.mark.asyncio
async def test_task_migration_preserves_existing_rows(tmp_path, monkeypatch):
    db_path = tmp_path / 'old.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / 'alembic.ini'))
    config.set_main_option('script_location', str(backend / 'alembic'))
    await asyncio.to_thread(command.upgrade, config, 'f6a8c0d2e4b6')
    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES (1,'old-user','test-only','user','2026-10-01')")
        connection.execute("INSERT INTO subjects(id,name,parent_id,sort,created_at) VALUES (1,'旧科目',NULL,0,'2026-10-01')")
        connection.execute("INSERT INTO questions(id,type,subject_id,difficulty,content,answer,options,images,content_hash,created_at,updated_at) VALUES (1,1,1,3,'旧题目','\"A\"','[\"选项\",\"另一选项\"]','[]',?,'2026-10-01','2026-10-01')", ('a' * 64,))
        connection.execute("INSERT INTO smart_doc_sessions(id,user_id,status,questions,image_urls,image_count,created_at,expires_at) VALUES ('old-preview',1,'ready','[]','[]',0,'2026-10-01','2026-10-30')")
        original_columns = ','.join(row[1] for row in connection.execute('PRAGMA table_info(questions)'))
        original = connection.execute('SELECT '+original_columns+' FROM questions').fetchall()
    await asyncio.to_thread(command.upgrade, config, 'head')
    await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(db_path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'export_tasks', 'export_task_admission','image_assets','image_drafts','image_asset_lock'} <= tables
        assert connection.execute('SELECT image_revision FROM questions').fetchall()==[(0,)]
        assert connection.execute('SELECT id,questions,review_version,review_state FROM smart_doc_sessions').fetchall()==[('old-preview','[]',1,'{}')]
        assert connection.execute('SELECT id,version FROM image_asset_lock').fetchall()==[(1,0)]
        assert connection.execute('SELECT id FROM export_task_admission').fetchall() == [(1,)]
        assert connection.execute('SELECT '+original_columns+' FROM questions').fetchall() == original
        from app.services.sqlite_restore import resolve_alembic_head
        assert connection.execute('SELECT version_num FROM alembic_version').fetchone()[0] == resolve_alembic_head(backend / 'alembic.ini', settings.database_url)
        connection.execute('PRAGMA foreign_keys=ON')
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
        row = ('a'*32,1,'old-user','b'*32,'c'*64,'question_export','queued','csv',1,'{}','[1]',1,0,'queued','2026-10-04','2026-10-04','d'*32)
        statement = 'INSERT INTO export_tasks(id,user_id,username,request_id,request_fingerprint,kind,status,format,watermark,parameters,question_ids,total_count,processed_count,phase,created_at,expires_at,runtime_generation) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'
        connection.execute(statement,row)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(statement,('e'*32,)+row[1:])
