"""真实会话中预览拆分不保存；保存/审核/导入沿用原版本契约。"""
from pathlib import Path
from uuid import uuid4
from datetime import timedelta
import pytest
from httpx import ASGITransport, AsyncClient
from app.main import app
from app.api import imports as api
from app.models.smart_doc_session import SmartDocSession
from app.models.user import User
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner
from tests.test_document_review import draft, save, review, confirm

SAMPLE = (Path(__file__).parent / 'fixtures/solution-answer.txt').read_text(encoding='utf-8')


async def setup_session(env):
    maker, _, prepare = env
    sid = uuid4().hex
    await prepare(sid, with_image=False)
    return sid


async def split(sid, state, **changes):
    q = state['questions'][0]
    body = {k: q.get(k) for k in ('type','difficulty','content_full','options','answer','explanation')}
    body.update(version=state['version'], index=1)
    body.update(changes)
    app.dependency_overrides[api.get_admin_user] = _owner
    try:
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            return await client.post(f'/api/imports/smart-doc/{sid}/draft/split',json=body)
    finally:
        app.dependency_overrides.pop(api.get_admin_user, None)


async def test_preview_is_read_only_then_saved_changes_require_review(smart_doc_env):
    sid = await setup_session(smart_doc_env)
    state = await save(sid, await draft(sid), answer=SAMPLE, explanation='已有解析 $x^2$')
    state = await review(sid, state)
    before = await draft(sid)
    response = await split(sid, state)
    assert response.status_code == 200, response.text
    proposal = response.json()['data']
    assert proposal['answer'].startswith('(1)$\\frac{12}{5}$')
    assert '(3)$10$' in proposal['answer'] and '【分析】' not in proposal['answer']
    assert proposal['explanation'].startswith('已有解析 $x^2$\n\n【分析】')
    assert '【点睛】' in proposal['explanation']
    assert await draft(sid) == before
    edited = await save(sid, before, answer=proposal['answer'], explanation=proposal['explanation'])
    assert edited['questions'][0]['answer_status'] == 'pending'
    assert (await draft(sid))['questions'][0]['answer'] == proposal['answer']
    edited = await review(sid, edited)
    result = await api.smart_doc_confirm(confirm(sid, edited, [1]), _owner())
    assert result.data.success == 1


@pytest.mark.parametrize('case', ['stale', 'expired', 'other-owner', 'ambiguous', 'duplicate-explanation'])
async def test_preview_guards_and_deduplication(smart_doc_env, case):
    maker, _, _ = smart_doc_env
    sid = await setup_session(smart_doc_env)
    state = await save(sid, await draft(sid), answer='【答案】甲\n【分析】原因')
    if case in ('expired','other-owner'):
        async with maker() as db:
            row = await db.get(SmartDocSession, sid)
            if case == 'expired': row.expires_at -= timedelta(days=2)
            else:
                db.add(User(id=8,username='other-owner',password_hash='x',role='admin'))
                row.user_id = 8
            await db.commit()
    changes = {'version':state['version']-1} if case == 'stale' else {}
    if case == 'ambiguous': changes['answer'] = '【答案】甲\n【答案】乙'
    if case == 'duplicate-explanation': changes['explanation'] = '【分析】原因'
    response = await split(sid, state, **changes)
    if case == 'duplicate-explanation':
        assert response.status_code == 200, response.text
        assert response.json()['data']['explanation'] == '【分析】原因'
    else:
        assert response.status_code == (404 if case == 'other-owner' else 400), response.text


@pytest.mark.parametrize('case', ['confirming', 'completed', 'imported', 'missing-title', 'unexplained-prefix', 'wrong-type', 'foreign-image'])
async def test_invalid_split_never_changes_saved_draft(smart_doc_env, case):
    maker, _, _ = smart_doc_env
    sid = await setup_session(smart_doc_env)
    state = await save(sid, await draft(sid), answer='【答案】甲\n【分析】原因')
    if case in ('confirming','completed','imported'):
        async with maker() as db:
            row = await db.get(SmartDocSession, sid)
            if case == 'imported': row.review_state = {**row.review_state, 'imported':[1]}
            else: row.status = case
            await db.commit()
    changes = {
        'missing-title': {'answer':'甲\n原因'},
        'unexplained-prefix': {'answer':'不能丢失的开头\n【答案】甲\n【详解】原因'},
        'wrong-type': {'type':3},
        'foreign-image': {'answer':'【答案】甲\n【详解】{{img:99}}'},
    }.get(case, {})
    before = await draft(sid)
    response = await split(sid,state,**changes)
    assert response.status_code == 400, response.text
    assert await draft(sid) == before


async def test_split_keeps_original_images_and_existing_explanation(smart_doc_env):
    maker, _, prepare = smart_doc_env
    sid = uuid4().hex
    await prepare(sid,with_image=True)
    state = await save(sid,await draft(sid),answer='【答案】甲\n【详解】原图 {{img:0}}',explanation='已有推导')
    before = await draft(sid)
    response = await split(sid,state)
    assert response.status_code == 200, response.text
    assert response.json()['data'] == {'answer':'甲','explanation':'已有推导\n\n【详解】原图 {{img:0}}'}
    assert await draft(sid) == before


@pytest.mark.parametrize('role', [None, 'user'])
async def test_split_requires_an_authenticated_administrator(smart_doc_env, role):
    from app.dependencies import get_current_user
    sid = await setup_session(smart_doc_env)
    state = await draft(sid)
    body = {k:state['questions'][0].get(k) for k in ('type','difficulty','content_full','options','answer','explanation')}
    body.update(version=state['version'], index=1)
    if role:
        app.dependency_overrides[get_current_user] = lambda: User(id=9,username='owner',password_hash='x',role=role)
    try:
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            response = await client.post(f'/api/imports/smart-doc/{sid}/draft/split',json=body)
        assert response.status_code == (403 if role else 401), response.text
    finally:
        app.dependency_overrides.pop(get_current_user,None)


@pytest.mark.parametrize('marker', ['{{img:99}}', '{{img:bad}}', '[附图99]'])
async def test_split_rejects_unsupported_answer_images(smart_doc_env, marker):
    sid = await setup_session(smart_doc_env)
    before = await draft(sid)
    response = await split(sid,before,answer='【答案】'+marker+'\n【详解】原因')
    assert response.status_code == 400, response.text
    assert await draft(sid) == before


async def test_split_preserves_quoted_section_label_in_answer(smart_doc_env):
    sid = await setup_session(smart_doc_env)
    state = await draft(sid)
    response = await split(sid,state,answer='【答案】字符串为“【解析】”，请原样填写。\n【详解】按原文抄写')
    assert response.status_code == 200, response.text
    assert response.json()['data'] == {'answer':'字符串为“【解析】”，请原样填写。','explanation':'【详解】按原文抄写'}


async def test_split_rejects_a_proposal_that_cannot_be_saved(smart_doc_env):
    sid = await setup_session(smart_doc_env)
    before = await draft(sid)
    response = await split(sid,before,answer='【答案】甲\n【详解】'+'x'*100001)
    assert response.status_code == 400, response.text
    assert await draft(sid) == before
