"""Answers must own their image references throughout durable import."""
import pytest
from sqlalchemy import select
from app.api import imports as api
from app.models.question import Question
from app.services.solution_sections import split_solution_sections
from app.schemas.question import QuestionCreate
from app.services.question_images import validate_question_images
from app.exceptions import BadRequestError, ValidationError
from types import SimpleNamespace
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner, PNG
from tests.test_document_image_assignment import seed_images
from tests.test_document_review import draft, save, review, confirm
import io
import json
from docx import Document
from fastapi import UploadFile


def test_explicit_answer_image_section_is_preserved_as_an_answer():
    result = split_solution_sections('题干\n【答案】{{img:0}}\n【解析】依据原图')
    assert result.answer == '{{img:0}}'
    assert not result.ambiguous


async def test_answer_only_manual_image_is_owned_reopened_and_committed(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    state = await save(sid, await draft(sid), type=5, options=None, answer='作图如下 {{img:2}}')
    assert state['unassigned_image_urls'] == []
    assert len(state['questions'][0]['image_urls']) == 2
    api._smart_doc_sessions.clear()
    state = await review(sid, await draft(sid))
    body = confirm(sid, state, [1])
    first = await api.smart_doc_confirm(body, _owner())
    assert (await api.smart_doc_confirm(body, _owner())).data.import_id == first.data.import_id
    async with smart_doc_env[0]() as db:
        q = (await db.execute(select(Question))).scalar_one()
        assert q.answer == '作图如下 {{img:1}}'
        assert len(q.images) == 2
        assert all((smart_doc_env[1] / image).read_bytes() == PNG for image in q.images)


@pytest.mark.parametrize('answer', ['{{img:3}}', '{{img:bad}}', '{{img:-1}}'])
async def test_answer_cannot_claim_foreign_or_invalid_images(smart_doc_env, answer):
    sid = await seed_images(smart_doc_env)
    before = await draft(sid)
    with pytest.raises(BadRequestError):
        await save(sid, before, type=5, options=None, answer=answer)
    assert await draft(sid) == before


@pytest.mark.parametrize('answer', ['{{img:0}}', '{{img:bad}}', '{{img:01}}'])
def test_normal_question_write_validates_answer_image_references(answer):
    question = QuestionCreate(type=5, subject_id=1, content='题干', answer=answer)
    with pytest.raises(ValidationError):
        validate_question_images(question)


def test_practice_payload_hides_answer_and_explanation_only_assets_until_feedback():
    from app.services.practice_service import practice_service
    question = SimpleNamespace(id=1, type=5, difficulty=3, content='画出答案图形', options=None,
        answer='{{img:0}}', explanation='{{img:1}}', images=['q/1/answer.png', 'q/1/explanation.png'],
        tags=[], subject=None, confirmed_answer='{{img:0}}')
    before = practice_service._question_to_dict(question)
    assert before['images'] == ['', '']
    assert before['has_image_references'] is True
    after = practice_service._question_to_dict(question, include_answer=True)
    assert after['images'] == question.images
    assert after['answer'] == question.answer


async def test_ai_restores_image_markers_in_answer_without_network(monkeypatch):
    from app.services.smart_parse_service import SmartParseService
    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, '_api_key', property(lambda _: 'test-only-key'))
    async def llm(text):
        assert '[附图0]' in text
        return json.dumps([{'type': 5, 'content': '画出所求图形', 'answer': '见[附图0]', 'explanation': ''}], ensure_ascii=False)
    monkeypatch.setattr(parser, '_call_llm', llm)
    result = await parser.parse('1. 画出所求图形\n【答案】见{{img:0}}')
    assert result['questions'][0]['answer'] == '见{{img:0}}'


async def test_native_word_answer_only_image_round_trips(smart_doc_env):
    document = Document()
    document.add_paragraph('1. 画出所求图形')
    answer = document.add_paragraph('【答案】参考图形：')
    answer.add_run().add_picture(io.BytesIO(PNG))
    document.add_paragraph('【解析】参照答案所示图形')
    stream = io.BytesIO(); document.save(stream); stream.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='answer.docx', file=stream), _owner())).data
    sid = preview['session_id']
    state = await draft(sid)
    assert state['unassigned_image_urls'] == []
    assert state['questions'][0]['answer'] == '参考图形：{{img:0}}'
    assert state['questions'][0]['image_urls'] == state['image_urls']
    assert '{{img:' not in state['questions'][0]['content_full']
    state = await review(sid, state)
    await api.smart_doc_confirm(confirm(sid, state, [1]), _owner())
    async with smart_doc_env[0]() as db:
        q = (await db.execute(select(Question))).scalar_one()
        assert q.answer == '参考图形：{{img:0}}'
        assert len(q.images) == 1
        assert (smart_doc_env[1] / q.images[0]).read_bytes() == PNG


def test_derived_crop_cannot_bypass_cumulative_temp_budget(tmp_path, monkeypatch):
    from app.config import settings
    from app.services.document_vision import _publish_crops
    sid = 'c' * 32
    directory = tmp_path / 'smart_doc' / sid
    directory.mkdir(parents=True)
    original = directory / 'img_0.png'
    original.write_bytes(b'x' * (1024 * 1024))
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    monkeypatch.setattr(settings, 'SMART_DOC_SESSION_MAX_MB', 1)
    doc = {'session_id': sid, 'image_count': 1, 'image_urls': ['original']}
    candidate = {'options': ['A. [图形选项]', 'B. 文字'], 'content_full': '题干'}
    with pytest.raises(BadRequestError, match='单会话容量'):
        _publish_crops(doc, candidate, [{'data': PNG, 'label': 'A', 'parent_image_index': 0}], 'native_text')
    assert list(directory.iterdir()) == [original]
    assert original.stat().st_size == 1024 * 1024
    assert doc['image_count'] == 1 and doc['image_urls'] == ['original']


async def test_new_import_reclaims_expired_sessions_before_budget_check(smart_doc_env, monkeypatch):
    from app.models.smart_doc_session import SmartDocSession
    from app.config import settings
    from datetime import datetime, timedelta, timezone
    old_sid = 'd' * 32
    await smart_doc_env[2](old_sid)
    async with smart_doc_env[0]() as db:
        row = await db.get(SmartDocSession, old_sid)
        row.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        await db.commit()
    monkeypatch.setattr(settings, 'SMART_DOC_TEMP_MAX_SESSIONS', 1)
    document = Document(); document.add_paragraph('1. 新题目正文\n【答案】文字答案')
    stream = io.BytesIO(); document.save(stream); stream.seek(0)
    result = (await api.smart_doc_import(UploadFile(filename='new.docx', file=stream), _owner())).data
    assert result['session_id'] != old_sid
    assert not (smart_doc_env[1] / 'smart_doc' / old_sid).exists()
    async with smart_doc_env[0]() as db:
        assert (await db.get(SmartDocSession, old_sid)).status == 'expired'


async def test_practice_api_reveals_answer_images_only_in_feedback(client, db_session, auth_headers):
    from app.models.subject import Subject
    subject = Subject(name='答案配图练习')
    db_session.add(subject); await db_session.flush()
    q = Question(subject_id=subject.id, type=5, content='画出所求图形', answer='见图 {{img:0}}',
                 explanation='依据 {{img:1}}', images=['q/1/answer.png', 'q/1/explanation.png'])
    db_session.add(q); await db_session.flush()
    response = await client.post('/api/practice/start', headers=auth_headers,
        json={'mode': 'sequential', 'filters': {'subject_id': subject.id, 'count': 1}})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    before = data['current_question']
    assert before['images'] == ['', ''] and before['has_image_references']
    assert 'answer' not in before and 'explanation' not in before
    feedback = await client.post(f"/api/practice/session/{data['session']['id']}/answer", headers=auth_headers,
        json={'question_id': q.id, 'answer': '我的作图'})
    assert feedback.status_code == 200, feedback.text
    result = feedback.json()['data']
    assert result['images'] == q.images
    assert result['correct_answer'] == q.answer
    assert result['explanation'] == q.explanation


def test_visual_type_change_cannot_drop_original_answer_image():
    from app.services.document_vision import _candidate
    original = {'index': 1, 'type': 5, 'content_full': '题目文字 {{img:0}}',
                'options': None, 'answer': '作图 {{img:1}}', 'explanation': ''}
    item = {'type': 1, 'content': '题目文字 {{img:0}}', 'options': ['A. 甲', 'B. 乙'],
            'answer': '', 'explanation': ''}
    with pytest.raises(ValueError, match='image ownership'):
        _candidate(json.dumps([item], ensure_ascii=False), original, 'native_word')


def test_source_fidelity_recovers_answer_only_image_dropped_by_model():
    from app.services.document_fidelity import prepare_document_preview
    doc = {'text': '1. 画出所求图形\n【答案】参考图 {{img:0}}', 'image_count': 1,
           'image_urls': ['source'], 'extraction': {'method': 'native_word'}}
    result = {'questions': [{'type': 5, 'content_full': '画出所求图形', 'answer': '模型遗漏配图',
                            'options': None, 'explanation': ''}], 'mode': 'ai', 'warning': ''}
    preview = prepare_document_preview(doc, result)
    assert preview['mode'] == 'heuristic'
    assert preview['questions'][0]['answer'] == '参考图 {{img:0}}'
    assert preview['unassigned_image_urls'] == []
