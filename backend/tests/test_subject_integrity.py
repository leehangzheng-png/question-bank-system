"""DATA-09 real transactions: hierarchy and referenced deletion must fail safely."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update, delete, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base, install_sqlite_foreign_keys
from app.main import app
from app.models.subject import Subject
from app.models.question import Question
from app.models.practice import PracticeSession, PracticeAnswer
from app.models.paper import Paper
from app.models.user import User
from app.services.auth_service import create_access_token
from app.services.cache_service import cache, CACHE_SUBJECT_TREE
from app.services.subject_service import subject_service


@pytest_asyncio.fixture
async def integrity_db(tmp_path, monkeypatch):
    import app.database as database
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "integrity.db"}',
                                 connect_args={'timeout': 2})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with maker() as db:
        user = User(username='integrity-admin', password_hash='test-only', role='admin')
        root = Subject(name='Root', sort=0)
        db.add_all([user, root]); await db.flush()
        child = Subject(name='Child', parent_id=root.id, sort=0)
        db.add(child); await db.flush()
        leaf = Subject(name='Leaf', parent_id=child.id, sort=0)
        db.add(leaf); await db.flush()
        questions = [Question(subject_id=leaf.id, type=3, difficulty=3,
            content=f'Integrity question {i}', answer=False) for i in range(2)]
        db.add_all(questions); await db.flush()
        qids = [q.id for q in questions]
        session = PracticeSession(user_id=user.id, mode='sequential',
            filters={'_qids': qids}, total_questions=2, answered_count=1, correct_count=1)
        db.add(session); await db.flush()
        db.add(PracticeAnswer(session_id=session.id, question_id=qids[0],
            user_answer='false', is_correct=True, time_spent_ms=12))
        db.add(Paper(user_id=user.id, title='Preserved paper',
            question_ids_order=[{'qid': qid, 'score': 5} for qid in qids], total_score=10))
        await db.commit()
        ids = {'root': root.id, 'child': child.id, 'leaf': leaf.id, 'qids': qids, 'session': session.id}
    monkeypatch.setattr(database, 'async_session_factory', maker)
    monkeypatch.setattr(database, 'engine', engine)
    cache.clear()
    headers = {'Authorization': 'Bearer ' + create_access_token(data={'sub': 'integrity-admin', 'role': 'admin'})}
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url='http://test', headers=headers) as client:
            yield client, maker, ids
    finally:
        cache.clear()
        await engine.dispose()


async def snapshot(maker):
    async with maker() as db:
        return {model.__tablename__: [dict(row) for row in (await db.execute(
            select(*model.__table__.columns).order_by(model.id))).mappings().all()]
            for model in (Subject, Question, PracticeSession, PracticeAnswer, Paper)}


@pytest.mark.asyncio
async def test_regular_update_rejects_self_parent_without_changes(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.put(f'/api/subjects/{ids["root"]}', json={'parent_id': ids['root']})
    assert reply.status_code == 400, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_move_rejects_descendant_parent_without_changes(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.put(f'/api/subjects/{ids["root"]}/move', params={'parent_id': ids['leaf'], 'sort': 3})
    assert reply.status_code == 400, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_create_rejects_missing_parent_as_4xx(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.post('/api/subjects/', json={'name': 'Orphan', 'parent_id': 99999})
    assert reply.status_code == 404, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_subject_with_questions_returns_conflict_and_preserves_references(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.delete(f'/api/subjects/{ids["leaf"]}')
    assert reply.status_code == 409, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_answered_question_delete_returns_conflict_and_keeps_history(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.delete(f'/api/questions/{ids["qids"][0]}')
    assert reply.status_code == 409, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_batch_including_answered_question_rejects_whole_batch(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.post('/api/questions/batch-delete', json={'ids': ids['qids']})
    assert reply.status_code == 409, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['update', 'move'])
async def test_all_parent_update_routes_reject_missing_parent(integrity_db, method):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    url = f'/api/subjects/{ids["child"]}'
    reply = await client.put(url if method == 'update' else url + '/move',
        **({'json': {'parent_id': 99999}} if method == 'update' else {'params': {'parent_id': 99999}}))
    assert reply.status_code == 404, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('parent', [0, -1, True, '1', 1.2, 9223372036854775808])
@pytest.mark.parametrize('method', ['create', 'update'])
async def test_invalid_json_parent_contract_is_422_without_writes(integrity_db, parent, method):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    if method == 'create':
        reply = await client.post('/api/subjects/', json={'name': 'Rejected', 'parent_id': parent})
    else:
        reply = await client.put(f'/api/subjects/{ids["child"]}', json={'parent_id': parent})
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [{'name': None}, {'sort': None}, {'name': '  '},
    {'sort': True}, {'sort': 2147483648}, {'name': 'valid', 'internal': 1}])
async def test_invalid_update_fields_never_null_or_overflow_database(integrity_db, payload):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.put(f'/api/subjects/{ids["child"]}', json=payload)
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('params', [{'parent_id': 0}, {'parent_id': -1},
    {'parent_id': 9223372036854775808}, {'sort': 2147483648}])
async def test_move_query_bounds_are_controlled_422(integrity_db, params):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.put(f'/api/subjects/{ids["child"]}/move', params=params)
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_detach_to_root_preserves_descendants_and_history(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.put(f'/api/subjects/{ids["child"]}', json={'parent_id': None})
    assert reply.status_code == 200, reply.text
    after = await snapshot(maker)
    changed = next(row for row in before['subjects'] if row['id'] == ids['child'])
    changed['parent_id'] = None
    assert after == before


@pytest.mark.asyncio
async def test_empty_ancestor_deletion_promotes_child_without_deleting_questions(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.delete(f'/api/subjects/{ids["root"]}')
    assert reply.status_code == 200, reply.text
    after = await snapshot(maker)
    before['subjects'] = [row for row in before['subjects'] if row['id'] != ids['root']]
    next(row for row in before['subjects'] if row['id'] == ids['child'])['parent_id'] = None
    assert after == before


@pytest.mark.asyncio
@pytest.mark.parametrize('batch', [False, True])
async def test_pending_question_deletion_skips_it_without_losing_graded_history(integrity_db, batch):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    qid = ids['qids'][1]
    reply = await client.post('/api/questions/batch-delete', json={'ids': [qid]}) if batch else \
        await client.delete(f'/api/questions/{qid}')
    assert reply.status_code == 200, reply.text
    after = await snapshot(maker)
    assert after['practice_answers'] == before['practice_answers']
    assert [q['id'] for q in after['questions']] == [ids['qids'][0]]
    assert after['papers'][0]['question_ids_order'] == [{'qid': ids['qids'][0], 'score': 5}]
    assert after['papers'][0]['total_score'] == 5
    reply = await client.get(f'/api/practice/session/{ids["session"]}/next')
    assert reply.status_code == 200, reply.text
    data = reply.json()['data']
    assert data['completed'] is True
    assert data['session'] == {'answered_count': 1, 'correct_count': 1, 'total_questions': 1,
        'accuracy': 100, 'is_completed': True, 'skipped_count': 1}
    assert (await snapshot(maker))['practice_answers'] == before['practice_answers']


@pytest.mark.asyncio
@pytest.mark.parametrize('batch', [False, True])
async def test_failure_after_delete_and_paper_update_rolls_back_every_record(integrity_db, monkeypatch, batch):
    from app.api import questions
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    async def fail(*args):
        raise RuntimeError('controlled retirement failure')
    monkeypatch.setattr(questions.assets, 'retire_questions', fail)
    reply = await client.post('/api/questions/batch-delete', json={'ids': [ids['qids'][1]]}) if batch else \
        await client.delete(f'/api/questions/{ids["qids"][1]}')
    assert reply.status_code == 500
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', ['cycle', 'orphan'])
async def test_corrupt_history_is_reported_without_hiding_or_rewriting_nodes(integrity_db, damage):
    client, maker, ids = integrity_db
    # Historical orphan data is constructed only in this temporary file.
    if damage == 'orphan':
        import sqlite3
        path = maker.kw['bind'].url.database
        with sqlite3.connect(path) as db:
            db.execute('UPDATE subjects SET parent_id=99999 WHERE id=?', (ids['root'],))
    else:
        async with maker() as db:
            await db.execute(update(Subject).where(Subject.id == ids['root']).values(parent_id=ids['leaf']))
            await db.commit()
    before = await snapshot(maker)
    reply = await client.get('/api/subjects/tree')
    assert reply.status_code == 409, reply.text
    reply = await client.put(f'/api/subjects/{ids["child"]}', json={'name': 'Must not mask corruption'})
    assert reply.status_code == 409, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_tree_and_list_ties_use_id_order(integrity_db):
    client, maker, ids = integrity_db
    async with maker() as db:
        db.add_all([Subject(name='Peer A', parent_id=ids['root'], sort=0),
            Subject(name='Peer B', parent_id=ids['root'], sort=0)])
        await db.commit()
    listing = (await client.get('/api/subjects/')).json()['data']
    assert [row['id'] for row in listing] == sorted(row['id'] for row in listing)
    tree = (await client.get('/api/subjects/tree')).json()['data']
    assert [row['id'] for row in tree[0]['children']] == sorted(row['id'] for row in tree[0]['children'])


@pytest.mark.asyncio
@pytest.mark.parametrize('routes', [('update', 'update'), ('move', 'move'), ('update', 'move')])
async def test_independent_requests_cannot_mutually_reparent(integrity_db, monkeypatch, routes):
    client, maker, ids = integrity_db
    async with maker() as db:
        peer = Subject(name='Concurrent peer')
        db.add(peer); await db.commit()
        peer_id = peer.id
    original = subject_service._lock_graph
    gate, ready = asyncio.Event(), 0
    async def together(db):
        nonlocal ready
        ready += 1
        if ready == 2: gate.set()
        await asyncio.wait_for(gate.wait(), 5)
        return await original(db)
    monkeypatch.setattr(subject_service, '_lock_graph', together)
    async def move(sid, parent, method):
        return await client.put(f'/api/subjects/{sid}' + ('/move' if method == 'move' else ''),
            **({'params': {'parent_id': parent}} if method == 'move' else {'json': {'parent_id': parent}}))
    replies = await asyncio.wait_for(asyncio.gather(move(ids['root'], peer_id, routes[0]),
        move(peer_id, ids['root'], routes[1])), 10)
    assert sorted(reply.status_code for reply in replies) == [200, 400], [r.text for r in replies]
    current = (await snapshot(maker))['subjects']
    parents = {row['id']: row['parent_id'] for row in current}
    assert not (parents[ids['root']] == peer_id and parents[peer_id] == ids['root'])


@pytest.mark.asyncio
async def test_delete_parent_and_create_child_never_leave_orphan(integrity_db, monkeypatch):
    client, maker, ids = integrity_db
    original = subject_service._lock_graph
    gate, ready = asyncio.Event(), 0
    async def together(db):
        nonlocal ready
        ready += 1
        if ready == 2: gate.set()
        await asyncio.wait_for(gate.wait(), 5)
        return await original(db)
    monkeypatch.setattr(subject_service, '_lock_graph', together)
    replies = await asyncio.gather(client.delete(f'/api/subjects/{ids["root"]}'),
        client.post('/api/subjects/', json={'name': 'Concurrent child', 'parent_id': ids['root']}))
    assert replies[0].status_code == 200, replies[0].text
    assert replies[1].status_code in (200, 404), replies[1].text
    parents = {row['id']: row['parent_id'] for row in (await snapshot(maker))['subjects']}
    assert all(parent is None or parent in parents for parent in parents.values())


@pytest.mark.asyncio
async def test_subject_busy_response_rolls_back_and_can_retry(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    async with maker() as lock:
        await lock.execute(update(Subject).values(sort=Subject.sort))
        reply = await client.put(f'/api/subjects/{ids["root"]}', json={'name': 'Retried'})
        assert reply.status_code == 503, reply.text
        await lock.rollback()
    assert await snapshot(maker) == before
    reply = await client.put(f'/api/subjects/{ids["root"]}', json={'name': 'Retried'})
    assert reply.status_code == 200, reply.text


@pytest.mark.asyncio
async def test_answer_and_delete_concurrently_preserve_session_consistency(integrity_db):
    client, maker, ids = integrity_db
    qid = ids['qids'][1]
    deletion, answer = await asyncio.gather(client.delete(f'/api/questions/{qid}'),
        client.post(f'/api/practice/session/{ids["session"]}/answer',
            json={'question_id': qid, 'answer': False, 'submission_id': uuid4().hex}))
    assert (deletion.status_code, answer.status_code) in [(200, 404), (409, 200)], (deletion.text, answer.text)
    reply = await client.get(f'/api/practice/session/{ids["session"]}/next')
    assert reply.status_code == 200, reply.text
    state = (await snapshot(maker))
    session = state['practice_sessions'][0]
    assert session['answered_count'] == len(state['practice_answers'])
    assert session['correct_count'] == sum(row['is_correct'] for row in state['practice_answers'])
    assert session['is_completed'] is True


@pytest.mark.asyncio
async def test_separate_processes_observe_committed_parent_changes(integrity_db, tmp_path):
    from tests.subprocess_support import python_process
    executable, environment = python_process()
    client, maker, ids = integrity_db
    async with maker() as db:
        peer = Subject(name='Process peer')
        db.add(peer); await db.commit()
        peer_id = peer.id
    worker = Path(__file__).with_name('subject_process_worker.py')
    go = tmp_path/'go'
    ready_files = [tmp_path/f'ready-{i}' for i in range(2)]
    processes = []
    try:
        for index, (sid, parent) in enumerate([(ids['root'], peer_id), (peer_id, ids['root'])]):
            processes.append(await asyncio.to_thread(subprocess.Popen,
                [executable, str(worker), maker.kw['bind'].url.database, str(sid), str(parent),
                    str(ready_files[index]), str(go)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
        deadline = asyncio.get_running_loop().time()+10
        while not all(path.exists() for path in ready_files):
            assert asyncio.get_running_loop().time() < deadline
            assert all(process.poll() is None for process in processes)
            await asyncio.sleep(.01)
        go.write_text('go', encoding='utf-8')
        outputs = await asyncio.gather(*(asyncio.to_thread(p.communicate, timeout=15) for p in processes))
        statuses = []
        for process, (stdout, stderr) in zip(processes, outputs):
            assert process.returncode == 0, stderr
            statuses.append(json.loads(stdout)['status'])
        assert sorted(statuses) == [200, 400]
        assert (await client.get('/api/subjects/tree')).status_code == 200
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                await asyncio.to_thread(process.wait, timeout=5)


@pytest.mark.asyncio
async def test_regular_update_rejects_descendant_parent(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.put(f'/api/subjects/{ids["root"]}', json={'parent_id': ids['leaf']})
    assert reply.status_code == 400, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('subject_id', [0, -1, 9223372036854775808])
@pytest.mark.parametrize('method', ['get', 'update', 'move', 'delete'])
async def test_subject_path_bounds_are_422(integrity_db, subject_id, method):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    url = f'/api/subjects/{subject_id}'
    if method == 'get': reply = await client.get(url)
    elif method == 'delete': reply = await client.delete(url)
    elif method == 'move': reply = await client.put(url + '/move')
    else: reply = await client.put(url, json={'name': 'Invalid path'})
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('existing_depth', [32, 33])
async def test_depth_bound_controls_writes_and_historical_tree_reads(integrity_db, existing_depth):
    client, maker, ids = integrity_db
    parent = ids['leaf']
    async with maker() as db:
        for depth in range(4, existing_depth + 1):
            subject = Subject(name=f'Depth {depth}', parent_id=parent)
            db.add(subject); await db.flush()
            parent = subject.id
        await db.commit()
    before = await snapshot(maker)
    reply = await client.get('/api/subjects/tree')
    assert reply.status_code == (200 if existing_depth == 32 else 409), reply.text
    reply = await client.post('/api/subjects/', json={'name': 'Too deep', 'parent_id': parent})
    assert reply.status_code == (400 if existing_depth == 32 else 409), reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_blank_create_is_422(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.post('/api/subjects/', json={'name': '  '})
    assert reply.status_code == 422
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_independent_root_creations_from_empty_graph(integrity_db):
    client, maker, ids = integrity_db
    async with maker() as db:
        for model in (PracticeAnswer, PracticeSession, Paper, Question, Subject):
            await db.execute(delete(model))
        await db.commit()
    replies = await asyncio.gather(*(client.post('/api/subjects/', json={'name': f'Root {i}'}) for i in range(3)))
    assert all(reply.status_code == 200 for reply in replies), [r.text for r in replies]
    subjects = (await snapshot(maker))['subjects']
    assert len(subjects) == 3
    assert all(row['parent_id'] is None for row in subjects)


@pytest.mark.asyncio
async def test_old_inflight_tree_cannot_refill_cache_after_committed_write(integrity_db, monkeypatch):
    from app.api import subjects
    client, maker, ids = integrity_db
    original = subjects.subject_repo.get_tree
    arrived, release = asyncio.Event(), asyncio.Event()
    paused = False
    async def delayed(db):
        nonlocal paused
        rows = await original(db)
        if not paused:
            paused = True
            arrived.set()
            await asyncio.wait_for(release.wait(), 5)
        return rows
    monkeypatch.setattr(subjects.subject_repo, 'get_tree', delayed)
    reader = asyncio.create_task(client.get('/api/subjects/tree'))
    try:
        await asyncio.wait_for(arrived.wait(), 5)
        reply = await client.put(f'/api/subjects/{ids["root"]}', json={'name': 'New committed name'})
        assert reply.status_code == 200, reply.text
        release.set()
        old = await reader
        assert old.status_code == 200
        assert old.json()['data'][0]['name'] == 'Root'
        assert cache.get(CACHE_SUBJECT_TREE) is None
        latest = await client.get('/api/subjects/tree')
        assert latest.json()['data'][0]['name'] == 'New committed name'
    finally:
        release.set()
        await asyncio.gather(reader, return_exceptions=True)


@pytest.mark.asyncio
async def test_tree_refilled_before_commit_is_invalidated_after_commit(integrity_db, monkeypatch):
    client, maker, ids = integrity_db
    original = subject_service.update
    arrived, release = asyncio.Event(), asyncio.Event()
    async def delayed(*args):
        result = await original(*args)
        arrived.set()
        await asyncio.wait_for(release.wait(), 5)
        return result
    monkeypatch.setattr(subject_service, 'update', delayed)
    writer = asyncio.create_task(client.put(f'/api/subjects/{ids["root"]}', json={'name': 'After commit'}))
    try:
        await asyncio.wait_for(arrived.wait(), 5)
        old = await client.get('/api/subjects/tree')
        assert old.status_code == 200
        assert old.json()['data'][0]['name'] == 'Root'
        assert cache.get(CACHE_SUBJECT_TREE) is not None
        release.set()
        assert (await writer).status_code == 200
        assert cache.get(CACHE_SUBJECT_TREE) is None
        latest = await client.get('/api/subjects/tree')
        assert latest.json()['data'][0]['name'] == 'After commit'
    finally:
        release.set()
        await asyncio.gather(writer, return_exceptions=True)


@pytest.mark.asyncio
async def test_subject_commit_lock_rolls_back_before_retry(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    async with maker() as reader:
        await reader.execute(text('BEGIN'))
        await reader.execute(select(Subject.id))
        reply = await client.put(f'/api/subjects/{ids["root"]}', json={'name': 'Commit retry'})
        assert reply.status_code == 503, reply.text
        await reader.rollback()
    assert await snapshot(maker) == before
    latest = await client.get('/api/subjects/tree')
    assert latest.json()['data'][0]['name'] == 'Root'
    reply = await client.put(f'/api/subjects/{ids["root"]}', json={'name': 'Commit retry'})
    assert reply.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['create', 'update', 'delete'])
async def test_subject_failure_after_mutation_rolls_back_graph(integrity_db, monkeypatch, action):
    from sqlalchemy.ext.asyncio import AsyncSession
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    original = AsyncSession.flush
    async def fail(db, *args, **kwargs):
        await original(db, *args, **kwargs)
        raise RuntimeError('controlled hierarchy flush failure')
    monkeypatch.setattr(AsyncSession, 'flush', fail)
    if action == 'create': reply = await client.post('/api/subjects/', json={'name': 'Rolled back'})
    elif action == 'update': reply = await client.put(f'/api/subjects/{ids["child"]}', json={'parent_id': None})
    else: reply = await client.delete(f'/api/subjects/{ids["root"]}')
    assert reply.status_code == 500
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('question_id', ['2', 2.0, True, 0, -1, 9223372036854775808])
async def test_batch_delete_rejects_ambiguous_or_out_of_range_ids(integrity_db, question_id):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.post('/api/questions/batch-delete', json={'ids': [question_id]})
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('question_id', [0, -1, 9223372036854775808])
async def test_single_delete_rejects_out_of_range_ids(integrity_db, question_id):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.delete(f'/api/questions/{question_id}')
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before


@pytest.mark.asyncio
async def test_batch_delete_rejects_unsupported_flags_without_deleting(integrity_db):
    client, maker, ids = integrity_db
    before = await snapshot(maker)
    reply = await client.post('/api/questions/batch-delete',
        json={'ids': [ids['qids'][1]], 'preview_only': True})
    assert reply.status_code == 422, reply.text
    assert await snapshot(maker) == before
