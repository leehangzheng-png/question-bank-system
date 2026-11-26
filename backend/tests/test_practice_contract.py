"""BIZ-01: invalid requests must not create or mutate practice records."""
import pytest
from sqlalchemy import func, select, text

from app.models.practice import PracticeAnswer, PracticeSession
from app.models.question import Question
from app.models.question_tag import QuestionTag
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.user import User
from app.models.wrong_book import WrongBookItem
from app.exceptions import BadRequestError
from app.services.practice_service import practice_service


async def seed_question(db):
    subject = Subject(name='Practice contract')
    db.add(subject)
    await db.flush()
    question = Question(subject_id=subject.id, type=3, difficulty=3,
                        content='A confirmed question', answer=False)
    db.add(question)
    await db.flush()
    return question


async def record_counts(db):
    return tuple([await db.scalar(select(func.count(model.id)))
                  for model in (PracticeSession, PracticeAnswer)])


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [
    {'mode': 'unsupported'},
    {'filters': {'count': 0}},
    {'filters': {'count': -1}},
    {'filters': {'count': None}},
    {'filters': {'count': '1'}},
    {'filters': {'count': 101}},
    {'mode': None}, {'mode': True}, {'mode': 1},
    {'filters': {'count': True}}, {'filters': {'count': 1.0}},
    {'filters': {'count': []}}, {'filters': {'count': {}}},
    {'filters': []}, {'filters': 'all'},
    {'filters': {'subject_id': 0}}, {'filters': {'subject_id': -1}},
    {'filters': {'subject_id': True}}, {'filters': {'subject_id': '1'}},
    {'filters': {'subject_id': 2**100}},
    {'filters': {'type': 0}}, {'filters': {'type': 6}},
    {'filters': {'type': '3'}}, {'filters': {'type': False}},
    {'filters': {'difficulty': 0}}, {'filters': {'difficulty': 6}},
    {'filters': {'difficulty': '3'}}, {'filters': {'difficulty': True}},
    {'filters': {'tag_ids': '1'}}, {'filters': {'tag_ids': None}},
    {'filters': {'tag_ids': [0]}}, {'filters': {'tag_ids': ['1']}},
    {'filters': {'tag_ids': [True]}}, {'filters': {'tag_ids': list(range(1, 102))}},
    {'filters': {'tag_ids': [2**100]}},
    {'filters': {'_qids': [1]}}, {'filters': {'_skipped_qids': [1]}},
    {'filters': {'typo': 1}}, {'count': 1},
])
async def test_start_rejects_invalid_contract_without_creating_session(
        client, auth_headers, db_session, payload):
    await seed_question(db_session)
    before = await record_counts(db_session)
    response = await client.post('/api/practice/start', headers=auth_headers, json=payload)
    assert 400 <= response.status_code < 500, response.text
    assert await record_counts(db_session) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,filters', [('other', None), ('random', {'count': 0}),
    ('random', {'count': '1'}), ('random', {'count': None}),
    ('random', {'_qids': [1]}), ('random', [])])
async def test_internal_start_uses_same_contract(db_session, test_user, mode, filters):
    await seed_question(db_session)
    with pytest.raises(BadRequestError):
        await practice_service.start_session(db_session, test_user.id, mode, filters)
    assert await record_counts(db_session) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('payload,mode,count', [({}, 'random', 20),
    ({'filters': None}, 'random', 20), ({'filters': {}}, 'random', 20),
    ({'mode': 'sequential', 'filters': {'count': 1}}, 'sequential', 1),
    ({'mode': 'sequential', 'filters': {'count': 100}}, 'sequential', 100),
    ({'filters': {'subject_id': None, 'type': None, 'difficulty': None, 'tag_ids': []}}, 'random', 20)])
async def test_valid_default_and_count_bounds(client, auth_headers, db_session, payload, mode, count):
    first = await seed_question(db_session)
    db_session.add_all([Question(subject_id=first.subject_id, type=3, difficulty=3,
        content=f'Question {i}', answer=True) for i in range(1, 105)])
    await db_session.flush()
    response = await client.post('/api/practice/start', headers=auth_headers, json=payload)
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['session']['mode'] == mode
    assert data['session']['total_questions'] == count
    assert data['session']['answered_count'] == 0
    assert data['session']['is_completed'] is False
    session = await db_session.get(PracticeSession, data['session']['id'])
    assert len(session.filters['_qids']) == len(set(session.filters['_qids'])) == count
    if mode == 'sequential':
        assert session.filters['_qids'] == sorted(session.filters['_qids'])
        assert data['current_question']['id'] == first.id
    assert 'answer' not in data['current_question']


async def seed_session(db, user_id, question, **overrides):
    values = dict(user_id=user_id, mode='sequential', filters={'_qids': [question.id]},
                  total_questions=1, answered_count=0, correct_count=0, is_completed=False)
    values.update(overrides)
    session = PracticeSession(**values)
    db.add(session)
    await db.flush()
    return session


def snapshot(session):
    return (session.filters, session.total_questions, session.answered_count,
            session.correct_count, session.is_completed, session.completed_at)


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('question_id', 0), ('question_id', -1),
    ('question_id', True), ('question_id', '1'), ('question_id', 1.0),
    ('question_id', None), ('question_id', 2**100), ('time_spent_ms', -1), ('time_spent_ms', True),
    ('time_spent_ms', '1'), ('time_spent_ms', None), ('time_spent_ms', 1.0),
    ('time_spent_ms', 2147483648), ('extra', 'injected')])
async def test_invalid_submission_contract_does_not_mutate(
        client, auth_headers, db_session, test_user, field, value):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question)
    before = snapshot(session)
    payload = {'question_id': question.id, 'answer': False, field: value}
    response = await client.post(f'/api/practice/session/{session.id}/answer',
                                 headers=auth_headers, json=payload)
    assert response.status_code == 422, response.text
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['empty', 'completed', 'outsider', 'duplicate'])
async def test_membership_and_completion_cannot_be_bypassed(
        client, auth_headers, db_session, test_user, state):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question)
    if state == 'empty':
        session.filters = {'_qids': []}
        session.total_questions = 0
    elif state == 'completed':
        session.is_completed = True
    elif state == 'outsider':
        session.filters = {'_qids': [question.id + 1000]}
    elif state == 'duplicate':
        db_session.add(PracticeAnswer(session_id=session.id, question_id=question.id,
            user_answer='false', is_correct=True))
        session.answered_count = session.correct_count = 1
    await db_session.flush()
    before, counts = snapshot(session), await record_counts(db_session)
    response = await client.post(f'/api/practice/session/{session.id}/answer',
        headers=auth_headers, json={'question_id': question.id, 'answer': False})
    assert response.status_code == 400, response.text
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == counts


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_filters', [None, [], 'broken', {}, {'_qids': None},
    {'_qids': '1'}, {'_qids': [True]}, {'_qids': ['1']}, {'_qids': [0]},
    {'_qids': [[1]]}, {'_qids': [2**100]}, {'_qids': [1, 1]}, {'_qids': [1], '_skipped_qids': None},
    {'_qids': [1], '_skipped_qids': [True]}, {'_qids': [1], '_skipped_qids': [1]}])
@pytest.mark.parametrize('action', ['answer', 'next', 'detail'])
async def test_malformed_persisted_membership_fails_closed(
        client, auth_headers, db_session, test_user, bad_filters, action):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question, filters=bad_filters)
    before = snapshot(session)
    url = f'/api/practice/session/{session.id}' + (f'/{action}' if action != 'detail' else '')
    response = (await client.post(url, headers=auth_headers,
        json={'question_id': question.id, 'answer': False}) if action == 'answer'
        else await client.get(url, headers=auth_headers))
    assert response.status_code == 400, response.text
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('overrides', [{'mode': 'other'}, {'total_questions': 0},
    {'total_questions': 2}, {'answered_count': 2}, {'answered_count': -1},
    {'correct_count': 1}, {'correct_count': -1}, {'answered_count': 1}])
async def test_inconsistent_progress_rejects_without_writes(
        client, auth_headers, db_session, test_user, overrides):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question, **overrides)
    before = snapshot(session)
    for action in ('answer', 'next'):
        url = f'/api/practice/session/{session.id}/{action}'
        response = (await client.post(url, headers=auth_headers,
            json={'question_id': question.id, 'answer': False}) if action == 'answer'
            else await client.get(url, headers=auth_headers))
        assert response.status_code == 400, response.text
        await db_session.refresh(session)
        assert snapshot(session) == before
        assert await record_counts(db_session) == (1, 0)


@pytest.mark.asyncio
async def test_explicit_empty_legacy_session_completes_without_grade(
        client, auth_headers, db_session, test_user):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question,
        filters={'_qids': []}, total_questions=0)
    response = await client.get(f'/api/practice/session/{session.id}/next', headers=auth_headers)
    assert response.status_code == 200
    data = response.json()['data']
    assert data['completed'] is True
    assert data['session']['total_questions'] == data['session']['answered_count'] == 0
    await db_session.refresh(session)
    assert session.completed_at is not None
    assert await record_counts(db_session) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['random', 'sequential', 'wrong_book'])
@pytest.mark.parametrize('filter_name', ['subject_id', 'type', 'difficulty', 'tag_ids'])
async def test_all_modes_apply_filters(client, auth_headers, db_session, test_user, mode, filter_name):
    first = await seed_question(db_session)
    second = await seed_question(db_session)
    second.type, second.answer, second.difficulty = 5, 'solution', 5
    tag = Tag(name='target')
    db_session.add(tag)
    # Seed tags via association after lazy relationship is initialized.
    await db_session.flush()
    db_session.add(QuestionTag(question_id=second.id, tag_id=tag.id))
    if mode == 'wrong_book':
        db_session.add_all([WrongBookItem(user_id=test_user.id, question_id=q.id)
            for q in (first, second)])
    await db_session.flush()
    value = {'subject_id': second.subject_id, 'type': 5, 'difficulty': 5, 'tag_ids': [tag.id]}[filter_name]
    response = await client.post('/api/practice/start', headers=auth_headers,
        json={'mode': mode, 'filters': {filter_name: value, 'count': 100}})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['session']['total_questions'] == 1
    assert data['current_question']['id'] == second.id


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['random', 'sequential', 'wrong_book'])
async def test_no_matching_questions_never_creates_session(
        client, auth_headers, db_session, test_user, mode):
    question = await seed_question(db_session)
    if mode == 'wrong_book':
        db_session.add(WrongBookItem(user_id=test_user.id, question_id=question.id))
        await db_session.flush()
    before = await record_counts(db_session)
    response = await client.post('/api/practice/start', headers=auth_headers,
        json={'mode': mode, 'filters': {'subject_id': question.subject_id + 1000}})
    assert response.status_code == 400, response.text
    assert await record_counts(db_session) == before


@pytest.mark.asyncio
async def test_owner_guard_and_missing_session_preserve_history(
        client, auth_headers, db_session, test_user):
    question = await seed_question(db_session)
    other = User(username='other-practice', password_hash=test_user.password_hash, role='user')
    db_session.add(other)
    await db_session.flush()
    session = await seed_session(db_session, other.id, question)
    before = snapshot(session)
    for sid in (session.id, session.id + 1000):
        for action in ('next', 'answer'):
            url = f'/api/practice/session/{sid}/{action}'
            response = (await client.post(url, headers=auth_headers,
                json={'question_id': question.id, 'answer': False}) if action == 'answer'
                else await client.get(url, headers=auth_headers))
            assert response.status_code == 404, response.text
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == (1, 0)


@pytest.mark.asyncio
async def test_valid_grading_then_completed_rejection(client, auth_headers, db_session, test_user):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question)
    url = f'/api/practice/session/{session.id}/answer'
    response = await client.post(url, headers=auth_headers,
        json={'question_id': question.id, 'answer': False, 'time_spent_ms': 2147483647})
    assert response.status_code == 200, response.text
    assert response.json()['data']['is_correct'] is True
    await db_session.refresh(session)
    assert (session.answered_count, session.correct_count, session.is_completed) == (1, 1, True)
    before = snapshot(session)
    response = await client.post(url, headers=auth_headers,
        json={'question_id': question.id, 'answer': False})
    assert response.status_code == 400
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('question_id,time', [(True, 0), ('1', 0), (1, True), (1, -1)])
async def test_internal_submit_cannot_bypass_input_contract(db_session, test_user, question_id, time):
    question = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, question)
    before = snapshot(session)
    with pytest.raises(BadRequestError):
        await practice_service.submit_answer(db_session, session, question_id, False, time)
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == (1, 0)


@pytest.mark.asyncio
async def test_wrong_book_does_not_select_another_users_mistakes(
        client, auth_headers, db_session, test_user):
    question = await seed_question(db_session)
    other = User(username='other-wrong', password_hash=test_user.password_hash, role='user')
    db_session.add(other)
    await db_session.flush()
    db_session.add(WrongBookItem(user_id=other.id, question_id=question.id))
    await db_session.flush()
    before = await record_counts(db_session)
    response = await client.post('/api/practice/start', headers=auth_headers,
        json={'mode': 'wrong_book'})
    assert response.status_code == 400, response.text
    assert await record_counts(db_session) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', ['inflated_correct', 'duplicate_records'])
@pytest.mark.parametrize('action', ['detail', 'next', 'answer'])
async def test_persisted_statistics_match_actual_answer_records(
        client, auth_headers, db_session, test_user, damage, action):
    first = await seed_question(db_session)
    second = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, first,
        filters={'_qids': [first.id, second.id]}, total_questions=2,
        answered_count=1, correct_count=1 if damage == 'inflated_correct' else 0,
        is_completed=damage == 'early_completed')
    db_session.add(PracticeAnswer(session_id=session.id, question_id=first.id,
        user_answer='true', is_correct=False))
    if damage == 'duplicate_records':
        # Deliberately recreate the pre-BIZ02 legacy schema inside this test's
        # active SQLite transaction; fixture rollback restores the unique index.
        await db_session.execute(text('DROP INDEX uq_practice_answer_session_question'))
        db_session.add(PracticeAnswer(session_id=session.id, question_id=first.id,
            user_answer='true', is_correct=False))
    await db_session.flush()
    before, counts = snapshot(session), await record_counts(db_session)
    url = f'/api/practice/session/{session.id}' + (f'/{action}' if action != 'detail' else '')
    response = (await client.post(url, headers=auth_headers,
        json={'question_id': second.id, 'answer': False}) if action == 'answer'
        else await client.get(url, headers=auth_headers))
    assert response.status_code == 400, response.text
    await db_session.refresh(session)
    assert snapshot(session) == before
    assert await record_counts(db_session) == counts


@pytest.mark.asyncio
async def test_early_completed_session_is_a_supported_settled_state(
        client, auth_headers, db_session, test_user):
    first = await seed_question(db_session)
    second = await seed_question(db_session)
    session = await seed_session(db_session, test_user.id, first,
        filters={'_qids': [first.id, second.id]}, total_questions=2,
        answered_count=1, correct_count=0, is_completed=True)
    db_session.add(PracticeAnswer(session_id=session.id, question_id=first.id,
        user_answer='true', is_correct=False))
    await db_session.flush()

    detail = await client.get(f'/api/practice/session/{session.id}', headers=auth_headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()['data']['is_completed'] is True
    assert detail.json()['data']['remaining'] == 1

    nxt = await client.get(f'/api/practice/session/{session.id}/next', headers=auth_headers)
    assert nxt.status_code == 200, nxt.text
    assert nxt.json()['data']['completed'] is True

    answer = await client.post(f'/api/practice/session/{session.id}/answer',
        headers=auth_headers, json={'question_id': second.id, 'answer': False})
    assert answer.status_code == 400, answer.text
    assert '已完成' in answer.json()['msg']


@pytest.mark.asyncio
@pytest.mark.parametrize('session_id', [0, -1, 2**100, 'not-an-id'])
@pytest.mark.parametrize('action', ['detail', 'next', 'answer'])
async def test_invalid_session_path_is_rejected_before_database_lookup(
        client, auth_headers, db_session, session_id, action):
    url = f'/api/practice/session/{session_id}' + (f'/{action}' if action != 'detail' else '')
    response = (await client.post(url, headers=auth_headers,
        json={'question_id': 1, 'answer': False}) if action == 'answer'
        else await client.get(url, headers=auth_headers))
    assert response.status_code == 422, response.text
    assert await record_counts(db_session) == (0, 0)
