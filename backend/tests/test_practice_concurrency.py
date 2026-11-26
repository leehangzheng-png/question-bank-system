"""BIZ-02: real file SQLite, distinct connections and committed requests."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import json
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, update, text
from sqlalchemy.exc import IntegrityError
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base, install_sqlite_foreign_keys
from app.exceptions import AppError
from app.models.practice import PracticeSession, PracticeAnswer
from app.models.question import Question
from app.models.subject import Subject
from app.models.user import User
from app.services.practice_service import practice_service
from app.services.auth_service import create_access_token


@pytest_asyncio.fixture
async def practice_db(tmp_path):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "practice.db"}',
                                 connect_args={'timeout': 2})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with maker() as db:
        user = User(username='practice-concurrency', password_hash='test-only', role='user')
        subject = Subject(name='Practice concurrency')
        db.add_all([user, subject])
        await db.flush()
        questions = [Question(subject_id=subject.id, type=3, difficulty=3,
            content=f'Question {i}', answer=False) for i in range(2)]
        db.add_all(questions)
        await db.flush()
        qids = [q.id for q in questions]
        session = PracticeSession(user_id=user.id, mode='sequential',
            filters={'_qids': qids}, total_questions=2)
        db.add(session)
        await db.commit()
        sid = session.id
    try:
        yield maker, sid, qids
    finally:
        await engine.dispose()


async def simultaneous_submissions(maker, sid, qids):
    ready = 0
    gate = asyncio.Event()

    async def submit(qid):
        nonlocal ready
        async with maker() as db:
            session = await practice_service.get_session(db, sid)
            ready += 1
            if ready == len(qids):
                gate.set()
            await asyncio.wait_for(gate.wait(), 5)
            try:
                response = await practice_service.submit_answer(db, session, qid, False, 10)
                await db.commit()
                return 200, response
            except AppError as exc:
                await db.rollback()
                return exc.status_code, exc.detail

    return await asyncio.wait_for(asyncio.gather(*(submit(qid) for qid in qids)), 10)


@pytest.mark.asyncio
async def test_distinct_connections_different_questions_keep_all_counters(practice_db):
    maker, sid, qids = practice_db
    responses = await simultaneous_submissions(maker, sid, qids)
    assert [code for code, _ in responses] == [200, 200], responses
    async with maker() as db:
        session = await db.get(PracticeSession, sid)
        answers = (await db.execute(select(PracticeAnswer))).scalars().all()
        assert len(answers) == 2
        assert (session.answered_count, session.correct_count, session.is_completed) == (2, 2, True)


@pytest.mark.asyncio
async def test_distinct_connections_same_question_never_duplicate(practice_db):
    maker, sid, qids = practice_db
    responses = await simultaneous_submissions(maker, sid, [qids[0], qids[0]])
    assert sorted(code for code, _ in responses) == [200, 400], responses
    async with maker() as db:
        session = await db.get(PracticeSession, sid)
        answers = (await db.execute(select(PracticeAnswer))).scalars().all()
        assert len(answers) == 1
        assert (session.answered_count, session.correct_count) == (1, 1)


@pytest_asyncio.fixture
async def practice_http(practice_db, monkeypatch):
    import app.database as database
    from app.main import app
    maker, sid, qids = practice_db
    monkeypatch.setattr(database, 'async_session_factory', maker)
    monkeypatch.setattr(database, 'engine', maker.kw['bind'])
    headers = {'Authorization': 'Bearer ' + create_access_token(data={
        'sub': 'practice-concurrency', 'role': 'user'})}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test', headers=headers) as client:
        yield client, maker, sid, qids


async def assert_progress(maker, sid, expected):
    async with maker() as db:
        session = await db.get(PracticeSession, sid)
        answers = (await db.execute(select(PracticeAnswer).where(PracticeAnswer.session_id == sid))).scalars().all()
        assert len(answers) == session.answered_count == expected
        assert session.correct_count == sum(answer.is_correct for answer in answers)
        assert len({answer.question_id for answer in answers}) == expected
        return session, answers


@pytest.mark.asyncio
async def test_parallel_http_same_token_returns_one_grade(practice_http):
    client, maker, sid, qids = practice_http
    payload = {'question_id': qids[0], 'answer': False, 'time_spent_ms': 15, 'submission_id': uuid4().hex}
    replies = await asyncio.gather(*(client.post(f'/api/practice/session/{sid}/answer', json=payload) for _ in range(6)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert all(reply.json()['data'] == replies[0].json()['data'] for reply in replies)
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
async def test_parallel_http_different_tokens_questions_finish_once(practice_http):
    client, maker, sid, qids = practice_http
    replies = await asyncio.gather(*(client.post(f'/api/practice/session/{sid}/answer', json={
        'question_id': qid, 'answer': False, 'submission_id': uuid4().hex}) for qid in qids))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    session, _ = await assert_progress(maker, sid, 2)
    assert session.is_completed and session.completed_at is not None


@pytest.mark.asyncio
async def test_same_question_different_tokens_do_not_replace_grade(practice_http):
    client, maker, sid, qids = practice_http
    replies = await asyncio.gather(*(client.post(f'/api/practice/session/{sid}/answer', json={
        'question_id': qids[0], 'answer': False, 'submission_id': uuid4().hex}) for _ in range(4)))
    assert sorted(reply.status_code for reply in replies) == [200, 400, 400, 400]
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['question', 'answer', 'time'])
async def test_token_reuse_for_different_payload_is_conflict(practice_http, change):
    client, maker, sid, qids = practice_http
    payload = {'question_id': qids[0], 'answer': False, 'time_spent_ms': 10, 'submission_id': uuid4().hex}
    first = await client.post(f'/api/practice/session/{sid}/answer', json=payload)
    assert first.status_code == 200
    key, value = {'question': ('question_id', qids[1]), 'answer': ('answer', True), 'time': ('time_spent_ms', 20)}[change]
    payload[key] = value
    reply = await client.post(f'/api/practice/session/{sid}/answer', json=payload)
    assert reply.status_code == 409, reply.text
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
async def test_lost_response_replay_preserves_original_grade_after_edit_and_completion(practice_http):
    client, maker, sid, qids = practice_http
    payload = {'question_id': qids[0], 'answer': False, 'time_spent_ms': 10, 'submission_id': uuid4().hex}
    url = f'/api/practice/session/{sid}/answer'
    first = await client.post(url, json=payload)
    assert first.status_code == 200
    original = first.json()['data']
    async with maker() as db:
        question = await db.get(Question, qids[0])
        question.answer = None
        question.explanation = 'Edited after grading'
        await db.commit()
    second = await client.post(url, json={'question_id': qids[1], 'answer': False})
    assert second.status_code == 200
    replay = await client.post(url, json=payload)
    assert replay.status_code == 200, replay.text
    data = replay.json()['data']
    assert {key: value for key, value in data.items() if key != 'session'} == {
        key: value for key, value in original.items() if key != 'session'}
    assert data['session']['is_completed'] and data['session']['answered_count'] == 2
    await assert_progress(maker, sid, 2)


@pytest.mark.asyncio
async def test_next_and_answer_use_same_database_fence(practice_http):
    client, maker, sid, qids = practice_http
    async with maker() as db:
        question = await db.get(Question, qids[1])
        question.answer = None
        await db.commit()
    answer, next_reply = await asyncio.gather(
        client.post(f'/api/practice/session/{sid}/answer', json={
            'question_id': qids[0], 'answer': False, 'submission_id': uuid4().hex}),
        client.get(f'/api/practice/session/{sid}/next'))
    assert answer.status_code == next_reply.status_code == 200, (answer.text, next_reply.text)
    session, _ = await assert_progress(maker, sid, 1)
    assert session.total_questions == 1
    assert session.filters['_skipped_qids'] == [qids[1]]
    assert session.is_completed


@pytest.mark.asyncio
async def test_unique_index_rejects_direct_duplicate_writer(practice_db):
    maker, sid, qids = practice_db
    async with maker() as db:
        db.add(PracticeAnswer(session_id=sid, question_id=qids[0], user_answer='false', is_correct=True))
        await db.commit()
    async with maker() as db:
        db.add(PracticeAnswer(session_id=sid, question_id=qids[0], user_answer='true', is_correct=False))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()
    async with maker() as db:
        assert len((await db.execute(select(PracticeAnswer))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_database_lock_returns_retryable_503_then_same_request_succeeds(practice_http):
    client, maker, sid, qids = practice_http
    url = f'/api/practice/session/{sid}/answer'
    payload = {'question_id': qids[0], 'answer': False, 'submission_id': uuid4().hex}
    async with maker() as lock:
        await lock.execute(update(PracticeSession).where(PracticeSession.id == sid)
            .values(answered_count=PracticeSession.answered_count))
        reply = await client.post(url, json=payload)
        assert reply.status_code == 503, reply.text
        assert '重试' in reply.json()['msg']
        await lock.rollback()
    await assert_progress(maker, sid, 0)
    success = await client.post(url, json=payload)
    assert success.status_code == 200, success.text
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
async def test_commit_lock_is_also_503_and_rolls_back_before_retry(practice_http):
    client, maker, sid, qids = practice_http
    payload = {'question_id': qids[0], 'answer': False, 'submission_id': uuid4().hex}
    async with maker() as reader:
        await reader.execute(text('BEGIN'))
        await reader.execute(select(PracticeSession.id))
        reply = await client.post(f'/api/practice/session/{sid}/answer', json=payload)
        assert reply.status_code == 503, reply.text
        await reader.rollback()
    await assert_progress(maker, sid, 0)
    reply = await client.post(f'/api/practice/session/{sid}/answer', json=payload)
    assert reply.status_code == 200, reply.text
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
async def test_failure_after_answer_insert_rolls_back_receipt_and_counters(practice_http, monkeypatch):
    client, maker, sid, qids = practice_http
    from sqlalchemy.ext.asyncio import AsyncSession
    original = AsyncSession.flush
    async def fail_after_flush(db, *args, **kwargs):
        grading = any(isinstance(item, PracticeAnswer) for item in db.new)
        await original(db, *args, **kwargs)
        if grading:
            raise RuntimeError('controlled post-insert failure')
    monkeypatch.setattr(AsyncSession, 'flush', fail_after_flush)
    payload = {'question_id': qids[0], 'answer': False, 'submission_id': uuid4().hex}
    with pytest.raises(RuntimeError, match='controlled post-insert'):
        await client.post(f'/api/practice/session/{sid}/answer', json=payload)
    await assert_progress(maker, sid, 0)
    monkeypatch.setattr(AsyncSession, 'flush', original)
    reply = await client.post(f'/api/practice/session/{sid}/answer', json=payload)
    assert reply.status_code == 200, reply.text
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', ['missing', 'empty', 'grade', 'answer'])
async def test_corrupted_receipt_is_rejected_without_regrading(practice_http, damage):
    client, maker, sid, qids = practice_http
    payload = {'question_id': qids[0], 'answer': False, 'submission_id': uuid4().hex}
    url = f'/api/practice/session/{sid}/answer'
    assert (await client.post(url, json=payload)).status_code == 200
    async with maker() as db:
        answer = (await db.execute(select(PracticeAnswer))).scalar_one()
        value = dict(answer.result_snapshot)
        if damage == 'grade': value['is_correct'] = False
        elif damage == 'answer': value['user_answer'] = True
        answer.result_snapshot = None if damage == 'missing' else {} if damage == 'empty' else value
        await db.commit()
    response = await client.post(url, json=payload)
    assert response.status_code == 400, response.text
    await assert_progress(maker, sid, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('token', ['', 'not-a-uuid', True, 123, [], {}])
async def test_invalid_submission_token_is_422_without_writes(practice_http, token):
    client, maker, sid, qids = practice_http
    reply = await client.post(f'/api/practice/session/{sid}/answer', json={
        'question_id': qids[0], 'answer': False, 'submission_id': token})
    assert reply.status_code == 422, reply.text
    await assert_progress(maker, sid, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['different', 'same', 'replay'])
async def test_separate_processes_share_database_fence(practice_db, tmp_path, case):
    from tests.subprocess_support import python_process
    executable, environment = python_process()
    maker, sid, qids = practice_db
    database_path = maker.kw['bind'].url.database
    worker = Path(__file__).with_name('practice_process_worker.py')
    token = uuid4().hex if case == 'replay' else '-'
    processes = []
    go = tmp_path / 'go'
    try:
        for index in range(2):
            qid = qids[index] if case == 'different' else qids[0]
            processes.append(await asyncio.to_thread(subprocess.Popen,
                [executable, str(worker), database_path, str(sid), str(qid),
                 str(tmp_path/f'ready-{index}'), str(go), token],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
        deadline = asyncio.get_running_loop().time() + 15
        while not all((tmp_path / f'ready-{index}').exists() for index in range(2)):
            assert asyncio.get_running_loop().time() < deadline, 'worker startup timed out'
            assert all(process.poll() is None for process in processes), 'worker exited before barrier'
            await asyncio.sleep(.02)
        go.write_text('go', encoding='utf-8')
        outputs = await asyncio.gather(*(asyncio.to_thread(process.communicate, timeout=15) for process in processes))
        replies = []
        for process, (stdout, stderr) in zip(processes, outputs):
            assert process.returncode == 0, stderr
            replies.append(json.loads(stdout.strip().splitlines()[-1]))
        assert sorted(reply['status'] for reply in replies) == ([200, 400] if case == 'same' else [200, 200])
        await assert_progress(maker, sid, 2 if case == 'different' else 1)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                await asyncio.to_thread(process.wait, timeout=5)
