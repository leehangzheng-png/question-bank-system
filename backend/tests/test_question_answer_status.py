"""IMP-11: historical unknown answers must never enter automatic grading."""
import pytest
from sqlalchemy import select

from app.models.question import Question
from app.models.subject import Subject
from app.models.practice import PracticeAnswer, PracticeSession
from app.models.wrong_book import WrongBookItem


@pytest.mark.asyncio
@pytest.mark.parametrize('qtype,answer,user_answer', [(1,'A','A'),(2,['A'],['A']),(3,False,False),
    (4,'zero','zero'),(5,'solution','solution'),(1,['A'],'A'),(5,['step1','step2'],'step1, step2'),
    (2,['A','Two'],['A','B'])])
async def test_known_answers_persist_and_remain_gradable(client,auth_headers,db_session,qtype,answer,user_answer):
    question = await historical_unknown(db_session,qtype)
    question.answer = answer
    await db_session.flush()
    detail = await client.get(f'/api/questions/{question.id}',headers=auth_headers)
    assert detail.json()['data']['answer_status'] == 'confirmed'
    started = await client.post('/api/practice/start',headers=auth_headers,
        json={'mode':'sequential','filters':{'subject_id':question.subject_id,'count':1}})
    assert started.status_code == 200, started.text
    assert 'answer' not in started.json()['data']['current_question']
    sid = started.json()['data']['session']['id']
    graded = await client.post(f'/api/practice/session/{sid}/answer',headers=auth_headers,
        json={'question_id':question.id,'answer':user_answer})
    assert graded.json()['data']['is_correct'] is True


@pytest.mark.asyncio
async def test_unknown_review_filter_and_explicit_manual_repair(client,auth_headers,db_session):
    question = await historical_unknown(db_session,3)
    detail = await client.get(f'/api/questions/{question.id}',headers=auth_headers)
    assert detail.json()['data']['answer_status'] == 'unknown'
    assert detail.json()['data']['answer'] is None
    listed = await client.get('/api/questions/',headers=auth_headers,params={'answer_status':'unknown'})
    assert listed.status_code == 200, listed.text
    assert question.id in [q['id'] for q in listed.json()['data']['items']]
    invalid = await client.put(f'/api/questions/{question.id}',headers=auth_headers,json={'answer':''})
    assert invalid.status_code in (400,422)
    assert (await client.get(f'/api/questions/{question.id}',headers=auth_headers)).json()['data']['answer_status'] == 'unknown'
    repaired = await client.put(f'/api/questions/{question.id}',headers=auth_headers,json={'answer':False})
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()['data']['answer_status'] == 'confirmed'
    assert repaired.json()['data']['answer'] is False
    listed = await client.get('/api/questions/',headers=auth_headers,params={'answer_status':'unknown'})
    assert question.id not in [q['id'] for q in listed.json()['data']['items']]


@pytest.mark.asyncio
async def test_existing_session_skips_unknown_without_wrong_answer_and_continues(client,auth_headers,db_session,test_user):
    unknown = await historical_unknown(db_session,3)
    known = Question(type=3,subject_id=unknown.subject_id,content='Known false',answer=False)
    db_session.add(known)
    await db_session.flush()
    session = PracticeSession(user_id=test_user.id,mode='sequential',filters={'_qids':[unknown.id,known.id]},
        total_questions=2,answered_count=0,correct_count=0)
    db_session.add(session)
    await db_session.flush()
    next_response = await client.get(f'/api/practice/session/{session.id}/next',headers=auth_headers)
    data = next_response.json()['data']
    assert data['current_question']['id'] == known.id
    assert data['session']['total_questions'] == 1
    assert data['session']['skipped_count'] == 1
    graded = await client.post(f'/api/practice/session/{session.id}/answer',headers=auth_headers,
        json={'question_id':known.id,'answer':False})
    assert graded.json()['data']['session']['is_completed'] is True
    records = (await db_session.execute(select(PracticeAnswer))).scalars().all()
    assert len(records) == 1 and records[0].is_correct is True


@pytest.mark.asyncio
async def test_all_unknown_session_completes_with_zero_grade(client,auth_headers,db_session,test_user):
    question = await historical_unknown(db_session,3)
    session = PracticeSession(user_id=test_user.id,mode='sequential',filters={'_qids':[question.id]},
        total_questions=1,answered_count=0,correct_count=0)
    db_session.add(session)
    await db_session.flush()
    response = await client.get(f'/api/practice/session/{session.id}/next',headers=auth_headers)
    data = response.json()['data']
    assert data['completed'] is True
    assert data['session']['total_questions'] == 0
    assert data['session']['answered_count'] == data['session']['correct_count'] == 0
    assert data['session']['is_completed'] is True
    assert not (await db_session.execute(select(PracticeAnswer))).scalars().all()
    known = Question(type=3,subject_id=question.subject_id,content='Unrelated known',answer=False)
    db_session.add(known)
    await db_session.flush()
    injected = await client.post(f'/api/practice/session/{session.id}/answer',headers=auth_headers,
        json={'question_id':known.id,'answer':False})
    assert injected.status_code == 400
    await db_session.refresh(session)
    assert session.answered_count == session.correct_count == 0
    assert not (await db_session.execute(select(PracticeAnswer))).scalars().all()


@pytest.mark.asyncio
async def test_answer_becoming_unknown_after_question_load_is_rejected(client,auth_headers,db_session):
    question = await historical_unknown(db_session,3)
    question.answer = False
    await db_session.flush()
    started = await client.post('/api/practice/start',headers=auth_headers,
        json={'mode':'sequential','filters':{'subject_id':question.subject_id,'count':1}})
    sid = started.json()['data']['session']['id']
    question.answer = '未知'
    await db_session.flush()
    assert question.answer is None and question.answer_review_original == '未知'
    response = await client.post(f'/api/practice/session/{sid}/answer',headers=auth_headers,
        json={'question_id':question.id,'answer':False})
    assert response.status_code == 400
    next_response = await client.get(f'/api/practice/session/{sid}/next',headers=auth_headers)
    assert next_response.json()['data']['session']['skipped_count'] == 1
    assert not (await db_session.execute(select(PracticeAnswer))).scalars().all()


@pytest.mark.asyncio
async def test_historical_unknown_wrong_book_item_visible_but_not_practiceable(client,auth_headers,db_session,test_user):
    question = await historical_unknown(db_session,3)
    session = PracticeSession(user_id=test_user.id,mode='wrong_book',filters={'_qids':[question.id]},
        total_questions=1,answered_count=1,correct_count=0,is_completed=True)
    db_session.add(session)
    await db_session.flush()
    db_session.add(PracticeAnswer(session_id=session.id,question_id=question.id,user_answer='false',is_correct=False))
    db_session.add(WrongBookItem(user_id=test_user.id,question_id=question.id))
    await db_session.flush()
    wrong = await client.get('/api/wrong-book',headers=auth_headers)
    assert wrong.json()['data']['total'] == 1
    assert wrong.json()['data']['items'][0]['answer'] is None
    started = await client.post('/api/practice/start',headers=auth_headers,json={'mode':'wrong_book'})
    assert started.status_code == 400
    assert len((await db_session.execute(select(PracticeAnswer))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_new_unknown_answer_cannot_be_published_or_spoofed(client,auth_headers,db_session):
    question = await historical_unknown(db_session,3)
    response = await client.post('/api/questions/',headers=auth_headers,json={'type':3,
        'subject_id':question.subject_id,'content':'Missing answer','answer':None,'answer_status':'confirmed'})
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('status,expected',[('unknown',1),('confirmed',0)])
async def test_answer_review_list_and_export_preview_share_membership(client,auth_headers,db_session,status,expected):
    question = await historical_unknown(db_session,3)
    listed = await client.get('/api/questions/',headers=auth_headers,
        params={'answer_status':status,'subject_id':question.subject_id})
    preview = await client.post('/api/exports/preview-count',headers=auth_headers,
        json={'scope':'filtered','filters':{'answer_status':status,'subject_id':question.subject_id}})
    assert listed.status_code == preview.status_code == 200, preview.text
    assert listed.json()['data']['total'] == preview.json()['data']['count'] == expected


async def historical_unknown(db, qtype):
    subject = Subject(name='Historical unknown')
    db.add(subject)
    await db.flush()
    question = Question(type=qtype,subject_id=subject.id,difficulty=3,content='Historical source',
        options=['One','Two'] if qtype in (1,2) else None,answer=None)
    db.add(question)
    await db.flush()
    return question


@pytest.mark.asyncio
@pytest.mark.parametrize('qtype',[1,2,3,4,5])
async def test_historical_unknown_not_selected_for_practice(client,auth_headers,db_session,qtype):
    question = await historical_unknown(db_session,qtype)
    response = await client.post('/api/practice/start',headers=auth_headers,
        json={'mode':'sequential','filters':{'subject_id':question.subject_id,'count':1}})
    assert response.status_code == 400, response.text
    assert not (await db_session.execute(select(PracticeSession))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.parametrize('qtype',[1,2,3,4,5])
async def test_unknown_in_existing_session_rejected_without_grade_or_counter_change(
        client,auth_headers,db_session,test_user,qtype):
    question = await historical_unknown(db_session,qtype)
    session = PracticeSession(user_id=test_user.id,mode='sequential',filters={'_qids':[question.id]},
        total_questions=1,answered_count=0,correct_count=0)
    db_session.add(session)
    await db_session.flush()
    response = await client.post(f'/api/practice/session/{session.id}/answer',headers=auth_headers,
        json={'question_id':question.id,'answer':False if qtype==3 else 'A'})
    assert response.status_code == 400, response.text
    await db_session.refresh(session)
    assert (session.answered_count,session.correct_count,session.is_completed) == (0,0,False)
    assert not (await db_session.execute(select(PracticeAnswer))).scalars().all()
