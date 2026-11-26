"""Offline hash repair: writes only its own candidate, with replayable evidence."""
import hashlib
import json
import os
import sqlite3
from contextlib import closing
import pytest
from app.services.hash_backfill import prepare_hash_job, apply_hash_job, HashLimits
from app.services.question_fingerprint import raw_question_hash, canonical_base_hash, image_fingerprint
from tests.image_fixtures import make_image


def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def history(tmp_path):
    source = tmp_path/'history.db'; uploads = tmp_path/'uploads'; uploads.mkdir()
    image = uploads/'q/1/a.png'; image.parent.mkdir(parents=True); image.write_bytes(make_image(color='red'))
    with closing(sqlite3.connect(source)) as db:
        db.execute('CREATE TABLE questions (id INTEGER PRIMARY KEY, type INTEGER, subject_id INTEGER, content TEXT, options JSON, answer JSON, images JSON, content_hash TEXT, explanation TEXT, updated_at TEXT, answer_status TEXT)')
        data = [
            (1,3,1,'judge',None,'错',[],None,'confirmed'),
            (2,5,1,'image {{img:0}}',None,'answer',['q/1/a.png'],'old-image','confirmed'),
            (3,5,1,'missing {{img:0}}',None,'answer',['q/1/missing.png'],'missing','confirmed'),
            (4,3,1,'unknown',None,None,[],'unknown','unknown'),
            (5,5,2,'text',None,'answer',[],'stale','confirmed'),
        ]
        db.executemany('INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            [(i,t,s,c,json.dumps(o),json.dumps(a,ensure_ascii=False),json.dumps(images),h,'preserved','2000-01-01',status)
             for i,t,s,c,o,a,images,h,status in data])
        db.commit()
    return source, uploads, image, tmp_path/'job'


def rows(path):
    with closing(sqlite3.connect(path)) as db: return db.execute('SELECT * FROM questions ORDER BY id').fetchall()


def test_prepare_and_batched_replay_change_only_candidate_hashes(history):
    source, uploads, image, job = history; original = digest(source); before = rows(source)
    state = prepare_hash_job(source, uploads, job)
    assert state['complete'] is True and state['rows'] == 5
    assert digest(source) == original and rows(job/'backup.sqlite3') == before
    plan = [json.loads(line) for line in (job/'plan.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [entry['status'] for entry in plan] == ['ready','ready','missing_image','unknown_answer','ready']
    backup_digest = digest(job/'backup.sqlite3')
    first = apply_hash_job(job, batch_size=2, max_batches=1)
    assert first['updated'] == 2 and first['remaining'] is True
    second = apply_hash_job(job, batch_size=2, max_batches=1)
    assert second['updated'] == 1 and second['remaining'] is False
    assert apply_hash_job(job)['updated'] == 0
    after = rows(job/'candidate.sqlite3')
    assert after[0][7] == canonical_base_hash('judge',3,None,'错')
    assert after[1][7] == image_fingerprint(canonical_base_hash('image {{img:0}}',5,None,'answer'), [digest(image)])
    for old, new in zip(before, after):
        assert old[:7] + old[8:] == new[:7] + new[8:]
    assert after[2][7] == 'missing' and after[3][7] == 'unknown'
    assert digest(source) == original and digest(job/'backup.sqlite3') == backup_digest


@pytest.mark.parametrize('target', ['plan.jsonl','backup.sqlite3'])
def test_tampered_plan_or_backup_prevents_any_candidate_write(history, target):
    source, uploads, image, job = history; prepare_hash_job(source, uploads, job)
    before = digest(job/'candidate.sqlite3')
    with (job/target).open('ab') as stream: stream.write(b' changed')
    with pytest.raises(ValueError): apply_hash_job(job)
    assert digest(job/'candidate.sqlite3') == before


@pytest.mark.parametrize('change', ['row','image','hash'])
def test_changed_candidate_or_image_rolls_back_entire_batch(history, change):
    source, uploads, image, job = history; prepare_hash_job(source, uploads, job)
    if change == 'image': image.write_bytes(make_image(color='blue'))
    else:
        with closing(sqlite3.connect(job/'candidate.sqlite3')) as db:
            db.execute('UPDATE questions SET '+('content' if change=='row' else 'content_hash')+'=? WHERE id=2', ['changed'])
            db.commit()
    before = rows(job/'candidate.sqlite3')
    with pytest.raises(ValueError): apply_hash_job(job, batch_size=100)
    assert rows(job/'candidate.sqlite3') == before


def test_candidate_hardlink_cannot_redirect_writes_to_source(history):
    source, uploads, image, job = history; prepare_hash_job(source, uploads, job)
    (job/'candidate.sqlite3').unlink(); os.link(source, job/'candidate.sqlite3')
    original = digest(source)
    with pytest.raises(ValueError): apply_hash_job(job)
    assert digest(source) == original


@pytest.mark.parametrize('boundary', ['rows','image_bytes','database_bytes','plan_bytes'])
def test_budget_failure_never_publishes_complete_job(history, boundary):
    source, uploads, image, job = history
    limits = HashLimits(**{'max_'+boundary: 1})
    with pytest.raises(ValueError): prepare_hash_job(source, uploads, job, limits=limits)
    with pytest.raises((OSError,ValueError)): apply_hash_job(job)


def test_active_wal_and_public_output_are_rejected(history):
    source, uploads, image, job = history
    wal = source.with_name(source.name+'-wal'); wal.write_bytes(b'active')
    with pytest.raises(ValueError): prepare_hash_job(source, uploads, job)
    wal.unlink()
    with pytest.raises(ValueError): prepare_hash_job(source, uploads, uploads/'public-job')
    assert not (uploads/'public-job').exists()


def test_large_image_hash_streams_within_explicit_budget(history):
    source, uploads, image, job = history
    image.write_bytes(image.read_bytes() + b'x' * (30*1024*1024))
    state = prepare_hash_job(source, uploads, job)
    assert state['image_bytes'] == image.stat().st_size
    assert apply_hash_job(job)['updated'] == 3


@pytest.mark.parametrize('size', [0,True,501])
def test_invalid_batch_controls_do_not_write(history, size):
    source, uploads, image, job = history; prepare_hash_job(source, uploads, job)
    before = digest(job/'candidate.sqlite3')
    with pytest.raises(ValueError): apply_hash_job(job, batch_size=size)
    assert digest(job/'candidate.sqlite3') == before


@pytest.mark.parametrize('field,value', [('content','broken {{img:0}}'),('explanation','broken {{img:0}}'),
    ('answer',json.dumps('broken {{img:0}}')),('content','bad {{img:01}}')])
def test_unresolved_or_malformed_image_markers_are_not_repaired(history, field, value):
    source, uploads, image, job=history
    with closing(sqlite3.connect(source)) as db:
        db.execute('UPDATE questions SET '+field+'=? WHERE id=5',(value,));db.commit()
    prepare_hash_job(source,uploads,job)
    plan=[json.loads(line) for line in (job/'plan.jsonl').read_text(encoding='utf-8').splitlines()]
    assert plan[-1]['status']=='invalid_reference'
    assert apply_hash_job(job)['updated']==2
    assert rows(job/'candidate.sqlite3')[-1][7]=='stale'


@pytest.mark.parametrize('change',['skipped_row','missing_image_restored','extra_row'])
def test_changed_skip_evidence_or_candidate_membership_rejects_before_commit(history, change):
    source, uploads, image, job=history;prepare_hash_job(source,uploads,job)
    if change=='missing_image_restored': (uploads/'q/1/missing.png').write_bytes(image.read_bytes())
    else:
        with closing(sqlite3.connect(job/'candidate.sqlite3')) as db:
            if change=='skipped_row':db.execute("UPDATE questions SET content='changed' WHERE id=4")
            else:db.execute('INSERT INTO questions SELECT 6,type,subject_id,content,options,answer,images,content_hash,explanation,updated_at,answer_status FROM questions WHERE id=5')
            db.commit()
    before=rows(job/'candidate.sqlite3')
    with pytest.raises(ValueError):apply_hash_job(job,batch_size=100)
    assert rows(job/'candidate.sqlite3')==before


def test_prepare_rejects_known_web_root_before_copying_source(history, monkeypatch):
    import app.services.hash_backfill as module
    source, uploads, image, job=history
    web=job.parent/'public';web.mkdir()
    monkeypatch.setattr(module,'_PUBLIC_ROOTS',(web,),raising=False)
    with pytest.raises(ValueError):prepare_hash_job(source,uploads,web/'job')
    assert list(web.iterdir())==[]


@pytest.mark.parametrize('public_kind',['uploads','web'])
def test_moved_job_cannot_be_applied_in_any_public_root(history, monkeypatch, public_kind):
    import app.services.hash_backfill as module
    source, uploads, image, job=history;prepare_hash_job(source,uploads,job)
    public=uploads if public_kind=='uploads' else job.parent/'public'
    public.mkdir(exist_ok=True)
    monkeypatch.setattr(module,'_PUBLIC_ROOTS',(public,),raising=False)
    moved=public/'moved-job';job.rename(moved)
    original=digest(moved/'candidate.sqlite3')
    with pytest.raises(ValueError):apply_hash_job(moved)
    assert digest(moved/'candidate.sqlite3')==original


def test_external_edit_between_batches_stops_job_without_overwriting_it(history, monkeypatch):
    import app.services.hash_backfill as module
    source,uploads,image,job=history;prepare_hash_job(source,uploads,job)
    original_connect=sqlite3.connect
    class Connection(sqlite3.Connection):
        injected=False
        def commit(self):
            super().commit()
            if not self.injected:
                self.injected=True
                with closing(original_connect(job/'candidate.sqlite3')) as other:
                    other.execute("UPDATE questions SET content='external edit' WHERE id=1");other.commit()
    def connect(path,*args,**kwargs):
        return original_connect(path,*args,**kwargs,factory=Connection)
    monkeypatch.setattr(module.sqlite3,'connect',connect)
    with pytest.raises(ValueError,match='changed'):
        apply_hash_job(job,batch_size=2)
    assert rows(job/'candidate.sqlite3')[0][3]=='external edit'


def test_source_becoming_active_during_snapshot_prevents_complete_job(history, monkeypatch):
    import app.services.hash_backfill as module
    source,uploads,image,job=history
    original_hash=module._hash;calls=0
    def hash_with_activity(path):
        nonlocal calls
        result=original_hash(path)
        if path==source:
            calls+=1
            if calls==2:Path(str(source)+'-wal').write_bytes(b'active after copy')
        return result
    from pathlib import Path
    monkeypatch.setattr(module,'_hash',hash_with_activity)
    with pytest.raises(ValueError):prepare_hash_job(source,uploads,job)
    assert not (job/'job.json').exists()
