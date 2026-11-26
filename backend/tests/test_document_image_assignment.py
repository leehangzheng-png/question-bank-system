"""Unassigned document images remain visible and can be assigned durably."""
from copy import deepcopy
import asyncio
import io
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.api import imports as api
from app.models.smart_doc_session import SmartDocSession
from app.models.question import Question
from app.models.import_record import ImportRecord
from app.models.image_asset import ImageAsset
from app.exceptions import BadRequestError
from tests.test_smart_doc_commit_integrity import smart_doc_env, PNG, _owner
from tests.test_document_review import draft, save, review, confirm


async def seed_images(env):
    maker, root, prepare = env
    sid = uuid4().hex
    await prepare(sid)
    for index in (1, 2):
        (root / 'smart_doc' / sid / f'img_{index}.png').write_bytes(PNG)
    async with maker() as db:
        row = await db.get(SmartDocSession, sid)
        row.image_urls = [f'/uploads/smart_doc/{sid}/img_{i}.png' for i in range(3)]
        row.image_count = 3
        row.questions = [dict(index=i, type=1, difficulty=3, content=f'题目{i}',
            content_full=f'题目{i} {{{{img:{i-1}}}}}', options=['A. 甲', 'B. 乙'],
            answer='A', explanation='', image_urls=[row.image_urls[i-1]]) for i in (1, 2)]
        await db.commit()
    return sid


async def test_unassigned_pool_survives_durable_reload(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    api._smart_doc_sessions.clear()
    state = await draft(sid)
    assert state['unassigned_image_urls'] == [state['image_urls'][2]]


async def test_preview_image_order_matches_commit_first_occurrence(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    async with smart_doc_env[0]() as db:
        row = await db.get(SmartDocSession, sid)
        questions = deepcopy(row.questions)
        questions[0].update(content_full='先看 {{img:1}} 再看 {{img:0}}', explanation='复用 {{img:1}}')
        row.questions = questions
        await db.commit()
    state = await draft(sid)
    assert state['questions'][0]['image_urls'] == [state['image_urls'][1], state['image_urls'][0]]


async def test_assign_unowned_image_to_explanation_and_reopen(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    state = await draft(sid)
    async with smart_doc_env[0]() as db:
        original = deepcopy((await db.get(SmartDocSession, sid)).questions)
    state = await save(sid, state, explanation='解法配图 {{img:2}}')
    assert state['questions'][0]['image_urls'] == [state['image_urls'][0], state['image_urls'][2]]
    api._smart_doc_sessions.clear()
    reopened = await draft(sid)
    assert reopened['unassigned_image_urls'] == []
    assert reopened['questions'][0]['explanation'] == '解法配图 {{img:2}}'
    async with smart_doc_env[0]() as db:
        row = await db.get(SmartDocSession, sid)
        assert row.questions == original


@pytest.mark.parametrize('field', ['content_full', 'options', 'explanation'])
async def test_assignment_review_commit_retry_preserves_all_field_images(smart_doc_env, field):
    sid = await seed_images(smart_doc_env)
    state = await review(sid, await draft(sid))
    changes = {'content_full': '题目1 {{img:0}} {{img:2}}',
               'options': ['A. 甲 {{img:2}}', 'B. 乙'],
               'explanation': '解析 {{img:2}}'}
    state = await save(sid, state, **{field: changes[field]})
    assert state['questions'][0]['answer_status'] == 'pending'
    with pytest.raises(BadRequestError, match='审核|核验'):
        await api.smart_doc_confirm(confirm(sid, state, [1]), _owner())
    state = await review(sid, state)
    body = confirm(sid, state, [1])
    first = await api.smart_doc_confirm(body, _owner())
    again = await api.smart_doc_confirm(body, _owner())
    assert first.data.import_id == again.data.import_id
    state = await draft(sid)
    assert state['unassigned_image_urls'] == []
    async with smart_doc_env[0]() as db:
        question = (await db.execute(select(Question))).scalar_one()
        assert len(question.images) == 2
        text = '\n'.join([question.content, *(question.options or []), question.explanation or ''])
        assert '{{img:0}}' in text and '{{img:1}}' in text and '{{img:2}}' not in text
        assert all((smart_doc_env[1] / image).read_bytes() == PNG for image in question.images)
        assert len((await db.execute(select(ImportRecord))).scalars().all()) == 1


async def test_manual_reference_can_be_reused_moved_released_and_reassigned(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    state = await save(sid, await draft(sid), explanation='{{img:2}} {{img:2}}')
    state = await save(sid, state, options=['A. 甲 {{img:2}}', 'B. 乙'], explanation='')
    assert len(state['questions'][0]['image_urls']) == 2
    state = await save(sid, state, options=['A. 甲', 'B. 乙'])
    assert state['unassigned_image_urls'] == [state['image_urls'][2]]
    state = await save(sid, state, index=2, explanation='{{img:2}}')
    assert state['unassigned_image_urls'] == []
    assert state['questions'][0]['image_urls'] == [state['image_urls'][0]]
    assert state['questions'][1]['image_urls'] == state['image_urls'][1:]


@pytest.mark.parametrize('changes', [
    {'content_full': '移除原图 {{img:2}}'},
    {'explanation': '抢占其他题 {{img:1}}'},
    {'explanation': '不存在 {{img:3}}'},
    {'explanation': '非法 {{img:-1}}'},
])
async def test_invalid_assignment_does_not_change_draft(smart_doc_env, changes):
    sid = await seed_images(smart_doc_env)
    before = await draft(sid)
    with pytest.raises(BadRequestError):
        await save(sid, before, **changes)
    assert await draft(sid) == before


async def test_manual_assignment_cannot_be_stolen_by_other_question(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    state = await save(sid, await draft(sid), explanation='{{img:2}}')
    with pytest.raises(BadRequestError):
        await save(sid, state, index=2, explanation='{{img:2}}')


async def test_concurrent_assignment_has_one_owner_and_stale_write_is_rejected(smart_doc_env):
    sid = await seed_images(smart_doc_env)
    state = await draft(sid)
    results = await asyncio.gather(*(save(sid, state, index=i, explanation='{{img:2}}')
                                    for i in (1, 2)), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, BadRequestError) for result in results) == 1
    after = await draft(sid)
    assert sum('{{img:2}}' in q['explanation'] for q in after['questions']) == 1
    with pytest.raises(BadRequestError, match='版本'):
        await save(sid, state, explanation='{{img:2}}')


async def test_native_word_25_images_budget_assignment_commit_and_pixels(smart_doc_env, monkeypatch, tmp_path):
    """Real DOCX container: 24 question images and one initially unassigned cover image."""
    from docx import Document
    from fastapi import UploadFile
    from tests.image_fixtures import make_image
    from app.services import document_vision
    from app.services.smart_parse_service import _heuristic_parse, smart_parse_service
    from app.services.smart_doc_parser import smart_doc_parser

    document = Document()
    images = [make_image(color=(i * 9, 80, 240 - i * 7)) for i in range(25)]
    document.add_paragraph('资料封面配图')
    document.add_picture(io.BytesIO(images[0]))
    document.add_paragraph('1. 根据以下附图选择正确结论')
    for image in images[1:]:
        document.add_picture(io.BytesIO(image))
    document.add_paragraph('A. 甲结论 B. 乙结论')
    document.add_paragraph('【答案】A')
    document.add_paragraph('【解析】结合题干附图核对')
    source = io.BytesIO()
    document.save(source)
    calls = []

    async def local_rules(text, timeout):
        calls.append(text)
        questions = [smart_parse_service._to_dict(q, i) for i, q in enumerate(_heuristic_parse(text))]
        return dict(questions=questions, total_count=len(questions), mode='heuristic')

    monkeypatch.setattr(document_vision, 'parse_document_text', local_rules)
    monkeypatch.setattr(smart_doc_parser, 'MAX_IMAGES', 20)
    with pytest.raises(BadRequestError, match='图片.*上限'):
        await api.smart_doc_import(UploadFile(file=io.BytesIO(source.getvalue()), filename='25-images.docx'), _owner())
    assert not calls
    monkeypatch.setattr(smart_doc_parser, 'MAX_IMAGES', 25)
    data = (await api.smart_doc_import(UploadFile(file=io.BytesIO(source.getvalue()), filename='25-images.docx'), _owner())).data
    sid = data['session_id']
    assert data['image_count'] == 25 and data['total_count'] == 1
    assert data['unassigned_image_urls'] == [data['image_urls'][0]]
    assert [(smart_doc_env[1] / 'smart_doc' / sid / f'img_{i}.png').read_bytes() for i in range(25)] == images
    api._smart_doc_sessions.clear()
    state = await draft(sid)
    assert state['unassigned_image_urls'] == [data['image_urls'][0]]
    state = await save(sid, state, explanation=state['questions'][0]['explanation'] + '\n{{img:0}} {{img:0}}')
    assert len(state['questions'][0]['image_urls']) == 25
    assert state['unassigned_image_urls'] == []
    state = await review(sid, state)
    body = confirm(sid, state, [1])
    first = await api.smart_doc_confirm(body, _owner())
    assert (await api.smart_doc_confirm(body, _owner())).data.import_id == first.data.import_id
    assert len(calls) == 1
    async with smart_doc_env[0]() as db:
        question = (await db.execute(select(Question))).scalar_one()
        assert len(question.images) == 25
        assert [(smart_doc_env[1] / image).read_bytes() for image in question.images] == images[1:] + images[:1]
        assert question.explanation.count('{{img:24}}') == 2
        assert len((await db.execute(select(ImageAsset))).scalars().all()) == 25
        assert len((await db.execute(select(ImportRecord))).scalars().all()) == 1
    assert not (smart_doc_env[1] / 'smart_doc' / sid).exists()
