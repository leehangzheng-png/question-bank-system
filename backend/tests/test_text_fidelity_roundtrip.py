"""Real adapters, persistent preview and confirmation preserve 10,000-char bodies.

Every HTTP request terminates in MockTransport; no external model is contacted.
"""
import hashlib
import io
import json

import httpx
import pytest
from docx import Document
from fastapi import UploadFile
from sqlalchemy import select

from app.api import imports as api
from app.models.question import Question
from app.models.smart_text_draft import SmartTextDraft
from app.services.llm_client import LLMClient
from app.services.smart_parse_service import SmartParseService, smart_parse_service
from tests.test_smart_text_draft import text_draft_env, _owner
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner as doc_owner
from tests.document_review_fixtures import reviewed_doc_body


def long_body(number):
    text = f'第{number}题的完整材料：' + ''.join(
        f'条件{index:04d}要求参数必须大于零，且保持原始顺序；' for index in range(500))
    tail = '末尾条件也必须全部保留'
    body = text[:10000-len(tail)] + tail
    assert len(body) == 10000
    return body


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


@pytest.mark.parametrize('provider', ['openai', 'anthropic', 'dashscope'])
@pytest.mark.parametrize('rewrite_middle', [False, True])
async def test_three_long_questions_survive_adapters_draft_and_confirmation(
    text_draft_env, monkeypatch, provider, rewrite_middle,
):
    bodies = [long_body(number) for number in (1, 2, 3)]
    calls = []
    original_client = httpx.AsyncClient
    def server(request):
        assert request.url.host == 'local-model.test'
        payload = json.loads(request.content)
        messages = (payload['input'] if provider == 'dashscope' else payload)['messages']
        prompt = messages[-1]['content']
        if provider == 'dashscope': prompt = prompt[0]['text']
        number = next(i for i, body in enumerate(bodies, 1) if body in prompt)
        calls.append(number)
        body = bodies[number-1]
        if rewrite_middle and number == 2: body = body.replace('大于零', '小于零', 1)
        reply = json.dumps([{'type': 5, 'content': body, 'answer': f'答案{number}'}], ensure_ascii=False)
        if provider == 'openai': data = {'choices': [{'message': {'content': reply}}]}
        elif provider == 'anthropic': data = {'content': [{'type': 'text', 'text': reply}]}
        else: data = {'output': {'choices': [{'message': {'content': [{'text': reply}]}}]}}
        return httpx.Response(200, json=data)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original_client(transport=httpx.MockTransport(server), **kw))
    monkeypatch.setattr(SmartParseService, '_api_key', property(lambda _: 'local-test-only'))
    monkeypatch.setattr(smart_parse_service, '_client', LLMClient(
        api_key='local-test-only', api_base='https://local-model.test', model='local-test', provider=provider))
    source = '\n'.join(f'{i}. {body}\n【答案】答案{i}' for i, body in enumerate(bodies, 1))
    response = await api.smart_parse(api.SmartParseRequest(text=source), _owner())
    preview = response.data
    assert calls == [1, 2, 3]
    assert preview.mode == ('mixed' if rewrite_middle else 'ai')
    assert [digest(q.content_full) for q in preview.questions] == list(map(digest, bodies))
    assert all(len(q.content) == 200 for q in preview.questions)
    async with text_draft_env() as db:
        draft = await db.get(SmartTextDraft, preview.draft_id)
        assert [digest(q['content_full']) for q in draft.questions] == list(map(digest, bodies))
    body = api.SmartConfirmRequest(draft_id=preview.draft_id, version=preview.version,
                                  questions=[q.model_dump() for q in preview.questions], subject_id=1)
    first = await api.smart_parse_confirm(body, _owner())
    retry = await api.smart_parse_confirm(body, _owner())
    assert retry.data.import_id == first.data.import_id
    async with text_draft_env() as db:
        saved = (await db.execute(select(Question).order_by(Question.id))).scalars().all()
        assert [digest(q.content) for q in saved] == list(map(digest, bodies))
        assert [q.answer for q in saved] == ['答案1', '答案2', '答案3']


async def test_native_word_long_body_survives_model_shortening_review_and_commit(smart_doc_env, monkeypatch):
    maker, _, _ = smart_doc_env
    body = long_body(1)
    document = Document()
    document.add_paragraph('1. ' + body)
    document.add_paragraph('【答案】明确答案')
    stream = io.BytesIO()
    document.save(stream)
    stream.seek(0)
    monkeypatch.setattr(SmartParseService, '_api_key', property(lambda _: 'local-test-only'))
    async def shortened(_):
        return json.dumps([{'type': 5, 'content': body[:200], 'answer': '明确答案'}], ensure_ascii=False)
    monkeypatch.setattr(smart_parse_service, '_call_llm', shortened)
    preview = (await api.smart_doc_import(UploadFile(file=stream, filename='10000字原生题.docx'), doc_owner())).data
    assert preview['mode'] == 'heuristic'
    assert digest(preview['questions'][0]['content_full']) == digest(body)
    confirm = await reviewed_doc_body(preview['session_id'])
    await api.smart_doc_confirm(confirm, doc_owner())
    async with maker() as db:
        saved = (await db.execute(select(Question))).scalars().one()
        assert digest(saved.content) == digest(body)
        assert saved.answer == '明确答案'
