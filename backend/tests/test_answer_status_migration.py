"""No live database: historical structures and answer values are copied fixtures."""
import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config import settings
from app.services.answer_format import answer_status_for_value
from app.services.sqlite_restore import SQLiteRestoreManager, RestoreValidationError


CASES = [(kind,value,['One','Two'] if kind in (1,2) else None,'unknown')
    for kind in range(1,6) for value in (None,'',' ','未知','unknown',[])] + [
    (1,'A',['One','Two'],'confirmed'), (1,'Two',['One','Two'],'confirmed'),
    (2,['A','B'],['One','Two'],'confirmed'), (2,['One','Two'],['One','Two'],'confirmed'),
    (3,False,None,'confirmed'), (3,'错误',None,'confirmed'), (3,0,None,'confirmed'),
    (4,'0',None,'confirmed'), (5,['step1','step2'],None,'confirmed'),
    (1,'H',['One','Two'],'unknown'), (1,'A',['One'],'unknown'), (2,['A','未知'],['One','Two'],'unknown'),
    (4,['valid','未知'],None,'unknown'), (5,{'guess':'answer'},None,'unknown')]


@pytest.mark.parametrize('kind,answer,options,status',CASES)
def test_central_classifier(kind,answer,options,status):
    assert answer_status_for_value(answer,kind,options) == status


async def copied_history(tmp_path,monkeypatch):
    path = tmp_path/'copied-history.db'
    monkeypatch.setattr(settings,'DB_TYPE','sqlite')
    monkeypatch.setattr(settings,'SQLITE_PATH',str(path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend/'alembic.ini'))
    config.set_main_option('script_location',str(backend/'alembic'))
    await asyncio.to_thread(command.upgrade,config,'a0b2c4d6e8f0')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO subjects (id,name,sort,created_at) VALUES (1,'history',0,'2026-01-01')")
        for index,(kind,answer,options,status) in enumerate(CASES,1):
            db.execute('INSERT INTO questions (id,type,subject_id,difficulty,content,options,answer,content_hash,created_at,updated_at) VALUES (?,?,1,3,?,?,?,?,?,?)',
                (index,kind,f'Source {index}',json.dumps(options),json.dumps(answer),f'hash-{index}','2026-01-01','2026-01-02'))
    return path,config


@pytest.mark.asyncio
async def test_history_upgrade_keeps_false_and_originals_without_changing_content_hash_or_times(tmp_path,monkeypatch):
    path,config = await copied_history(tmp_path,monkeypatch)
    with sqlite3.connect(path) as db:
        before = db.execute('SELECT id,type,content,options,content_hash,created_at,updated_at FROM questions ORDER BY id').fetchall()
    # This test targets the answer-state revision and its own downgrade fence;
    # later receipt revisions have an independent, irreversible audit contract.
    await asyncio.to_thread(command.upgrade,config,'b1c3d5e7f9a0')
    await asyncio.to_thread(command.upgrade,config,'b1c3d5e7f9a0')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT id,type,content,options,content_hash,created_at,updated_at FROM questions ORDER BY id').fetchall() == before
        rows = db.execute('SELECT answer,answer_status,answer_review_original FROM questions ORDER BY id').fetchall()
        for (answer,status,original),(_,raw,_,expected) in zip(rows,CASES):
            assert status == expected
            # SQLite JSON affinity returns bare JSON numbers as native integers.
            decoded = json.loads(answer) if isinstance(answer,str) else answer
            decoded_original = json.loads(original) if isinstance(original,str) else original
            assert decoded == (raw if expected == 'confirmed' else None)
            assert decoded_original == (raw if expected == 'unknown' else None)
    with pytest.raises(RuntimeError,match='lose answer review'):
        await asyncio.to_thread(command.downgrade,config,'a0b2c4d6e8f0')


@pytest.mark.asyncio
@pytest.mark.parametrize('column',['answer_status','answer_review_original'])
async def test_restore_rejects_head_stamped_database_missing_answer_state(tmp_path,monkeypatch,column):
    path,config = await copied_history(tmp_path,monkeypatch)
    await asyncio.to_thread(command.upgrade,config,'head')
    with sqlite3.connect(path) as db:
        if column == 'answer_status':
            db.execute('DROP INDEX idx_questions_answer_status')
        db.execute(f'ALTER TABLE questions DROP COLUMN {column}')
    manager = SQLiteRestoreManager(live_db=path,upload_root=tmp_path/'uploads',backup_root=tmp_path/'backups',
        expected_revision='b1c3d5e7f9a0',max_sql_bytes=1024**2)
    with pytest.raises(RestoreValidationError):
        await asyncio.to_thread(manager.validate_database,path)


@pytest.mark.asyncio
async def test_preexisting_review_column_refuses_before_any_mutation(tmp_path,monkeypatch):
    path,config = await copied_history(tmp_path,monkeypatch)
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE questions ADD COLUMN answer_status INTEGER')
        before = db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()
    with pytest.raises(RuntimeError,match='manual schema audit'):
        await asyncio.to_thread(command.upgrade,config,'head')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall() == before
