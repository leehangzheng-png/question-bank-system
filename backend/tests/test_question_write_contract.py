"""DATA-08: question creation/update preserve valid final state through HTTP."""
import pytest
from tests.conftest import create_test_subject, create_test_tag, create_test_question


@pytest.mark.asyncio
async def test_create_rejects_choice_answer_outside_its_options(client, auth_headers):
    subject = await create_test_subject(client, headers=auth_headers)
    response = await client.post('/api/questions/', headers=auth_headers, json={
        'type': 1, 'subject_id': subject['id'], 'content': '越界答案',
        'options': ['甲', '乙'], 'answer': 'C',
    })
    assert response.status_code == 422
    listed = (await client.get('/api/questions/')).json()['data']
    assert listed['total'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'options': ['甲', '乙']},
    {'type': 3},
    {'answer': 'H'},
])
async def test_update_validates_merged_question_before_any_change(client, auth_headers, changes):
    subject = await create_test_subject(client, headers=auth_headers)
    created = await create_test_question(client, subject['id'], headers=auth_headers,
        options=['甲', '乙', '丙'], answer='C')
    response = await client.put(f"/api/questions/{created['id']}", headers=auth_headers,
        json={'content': '不应保存的新题干', **changes})
    assert response.status_code == 422
    current = (await client.get(f"/api/questions/{created['id']}")).json()['data']
    assert current == created


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', [False, True])
async def test_update_rejects_duplicate_or_missing_tags_without_erasing_old_tags(client, auth_headers, missing):
    subject = await create_test_subject(client, headers=auth_headers)
    tag = await create_test_tag(client, headers=auth_headers)
    created = await create_test_question(client, subject['id'], headers=auth_headers,
        tag_ids=[tag['id']])
    invalid_ids = [tag['id'], 999999] if missing else [tag['id'], tag['id']]
    response = await client.put(f"/api/questions/{created['id']}", headers=auth_headers,
        json={'content': '不应保存的新题干', 'tag_ids': invalid_ids})
    assert response.status_code in (400, 404)
    current = (await client.get(f"/api/questions/{created['id']}")).json()['data']
    assert current == created


@pytest.fixture
def question_preview(client, auth_headers, db_session, monkeypatch):
    import json
    from contextlib import asynccontextmanager
    import app.services.import_service as import_module

    @asynccontextmanager
    async def memory_connection():
        yield db_session

    monkeypatch.setattr(import_module, 'async_session_factory', memory_connection)

    async def preview(question):
        response = await client.post('/api/imports/preview', headers=auth_headers,
            files={'file': ('contract.json', json.dumps([question], ensure_ascii=False).encode(), 'application/json')})
        assert response.status_code == 200, response.text
        return response.json()['data']['items'][0]['is_duplicate']
    return preview


@pytest.mark.asyncio
async def test_created_question_is_detected_as_duplicate_after_answer_normalization(client, auth_headers, question_preview):
    subject = await create_test_subject(client, headers=auth_headers)
    created = await create_test_question(client, subject['id'], headers=auth_headers,
        content='归一化查重题', options=['甲', '乙'], answer='a')
    assert created['answer'] == 'A'
    assert await question_preview({'type': 1, 'content': '归一化查重题', 'options': ['甲', '乙'], 'answer': 'A'}) is True


@pytest.mark.asyncio
@pytest.mark.parametrize('changes,new', [
    ({'content': '新查重题'}, {'type': 1, 'content': '新查重题', 'options': ['甲', '乙'], 'answer': 'A'}),
    ({'answer': 'b'}, {'type': 1, 'content': '旧查重题', 'options': ['甲', '乙'], 'answer': 'B'}),
    ({'options': ['一', '二']}, {'type': 1, 'content': '旧查重题', 'options': ['一', '二'], 'answer': 'A'}),
    ({'type': 2, 'answer': 'AB'}, {'type': 2, 'content': '旧查重题', 'options': ['甲', '乙'], 'answer': ['A', 'B']}),
])
async def test_edit_replaces_duplicate_identity_with_final_normalized_values(client, auth_headers, question_preview, changes, new):
    subject = await create_test_subject(client, headers=auth_headers)
    old = {'type': 1, 'content': '旧查重题', 'options': ['甲', '乙'], 'answer': 'A'}
    created = await create_test_question(client, subject['id'], headers=auth_headers, **old)
    assert await question_preview(old) is True
    edited = await client.put(f"/api/questions/{created['id']}", headers=auth_headers, json=changes)
    assert edited.status_code == 200, edited.text
    assert await question_preview(new) is True
    assert await question_preview(old) is False


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('invalid', [
    {'options': ['甲', '   ']},
    {'options': ['选项'] * 9},
    {'content': '   '},
    {'answer': ['A', 'B']},
    {'type': 2, 'answer': ['A', '']},
    {'type': 2, 'answer': ['A', True]},
    {'type': 4, 'answer': None},
    {'type': 4, 'answer': True},
    {'type': 4, 'answer': '   '},
    {'type': 5, 'answer': '?'},
    {'type': 5, 'answer': {'value': '答案'}},
])
async def test_invalid_final_question_is_rejected_without_partial_write(client, auth_headers, method, invalid):
    subject = await create_test_subject(client, headers=auth_headers)
    valid = {'type': 1, 'subject_id': subject['id'], 'content': '原题', 'options': ['甲', '乙'], 'answer': 'A'}
    if method == 'PUT':
        original = await create_test_question(client, subject['id'], headers=auth_headers, content='原题', options=['甲', '乙'])
        url = f"/api/questions/{original['id']}"
        payload = {'explanation': '不得部分写入', **invalid}
    else:
        url = '/api/questions/'
        payload = {**valid, **invalid}
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422
    if method == 'PUT':
        assert (await client.get(url)).json()['data'] == original
    else:
        assert (await client.get('/api/questions/')).json()['data']['total'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('changes', [
    {'tag_ids': [True]}, {'tag_ids': [1.0]}, {'tag_ids': ['1']},
    {'subject_id': True}, {'type': True}, {'difficulty': True},
])
async def test_write_rejects_coerced_ids_and_boolean_numeric_fields(client, auth_headers, method, changes):
    subject = await create_test_subject(client, headers=auth_headers)
    await create_test_tag(client, headers=auth_headers)
    valid = {'type': 1, 'subject_id': subject['id'], 'content': '严格字段题', 'options': ['甲', '乙'], 'answer': 'A'}
    if method == 'PUT':
        original = await create_test_question(client, subject['id'], headers=auth_headers)
        url = f"/api/questions/{original['id']}"
        payload = changes
    else:
        url = '/api/questions/'
        payload = {**valid, **changes}
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422
    if method == 'PUT':
        assert (await client.get(url)).json()['data'] == original
    else:
        assert (await client.get('/api/questions/')).json()['data']['total'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('qtype,answer,want', [
    (1, 'a', 'A'), (1, ['B'], 'B'), (1, 'B. 乙', 'B'), (1, '乙', '乙'),
    (2, 'AC', ['A', 'C']), (2, 'A、C', ['A', 'C']),
    (2, ['A. 甲', 'C. 丙'], ['A', 'C']), (2, ['甲', '丙'], ['甲', '丙']),
    (3, False, False), (3, '错', False), (3, 'false', False), (3, 0, False),
    (3, '正确', True), (4, '3/4|0.75；四分之三', '3/4|0.75；四分之三'),
    (4, ['甲', '乙'], '甲, 乙'), (5, '保留答案原文', '保留答案原文'),
])
async def test_five_types_keep_valid_legacy_normalization_on_create_and_update(client, auth_headers, qtype, answer, want):
    subject = await create_test_subject(client, headers=auth_headers)
    response = await client.post('/api/questions/', headers=auth_headers, json={
        'type': qtype, 'subject_id': subject['id'], 'content': '兼容题',
        'options': ['甲', '乙', '丙'] if qtype in (1, 2) else None, 'answer': answer,
    })
    assert response.status_code == 200, response.text
    created = response.json()['data']
    assert created['answer'] == want
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    edited = await client.put(f"/api/questions/{original['id']}", headers=auth_headers, json={
        'type': qtype, 'answer': answer, 'options': ['甲', '乙', '丙'] if qtype in (1, 2) else None,
    })
    assert edited.status_code == 200, edited.text
    current = (await client.get(f"/api/questions/{original['id']}")).json()['data']
    assert current['answer'] == want
    if qtype == 3:
        assert isinstance(current['answer'], bool)


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['type', 'subject_id', 'difficulty', 'content', 'answer', 'options', 'tag_ids'])
async def test_explicit_null_required_or_choice_fields_is_rejected_without_change(client, auth_headers, field):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    url = f"/api/questions/{original['id']}"
    response = await client.put(url, headers=auth_headers, json={field: None})
    assert response.status_code == 422
    assert (await client.get(url)).json()['data'] == original


@pytest.mark.asyncio
async def test_partial_update_preserves_omitted_values_and_empty_tags_clears_them(client, auth_headers, question_preview):
    subject = await create_test_subject(client, headers=auth_headers)
    tag = await create_test_tag(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers,
        content='局部更新题', options=['甲', '乙'], answer='B', tag_ids=[tag['id']], explanation='旧解析')
    url = f"/api/questions/{original['id']}"
    response = await client.put(url, headers=auth_headers, json={'difficulty': 5})
    assert response.status_code == 200, response.text
    current = (await client.get(url)).json()['data']
    for field in ('type', 'subject_id', 'content', 'options', 'answer', 'tags', 'explanation', 'images'):
        assert current[field] == original[field]
    assert await question_preview({'type': 1, 'content': '局部更新题', 'options': ['甲', '乙'], 'answer': 'B'}) is True
    response = await client.put(url, headers=auth_headers, json={'tag_ids': [], 'explanation': None})
    assert response.status_code == 200, response.text
    current = (await client.get(url)).json()['data']
    assert current['tags'] == []
    assert current['explanation'] is None
    assert current['answer'] == 'B'


@pytest.mark.asyncio
async def test_missing_subject_and_tags_create_or_update_leave_no_partial_changes(client, auth_headers):
    subject = await create_test_subject(client, headers=auth_headers)
    for changes in ({'subject_id': 999999}, {'tag_ids': [999999]}):
        response = await client.post('/api/questions/', headers=auth_headers, json={
            'type': 1, 'subject_id': subject['id'], 'content': '新题', 'options': ['甲', '乙'], 'answer': 'A', **changes})
        assert response.status_code in (400, 404)
    assert (await client.get('/api/questions/')).json()['data']['total'] == 0
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    url = f"/api/questions/{original['id']}"
    response = await client.put(url, headers=auth_headers, json={'content': '不应更新', 'subject_id': 999999})
    assert response.status_code in (400, 404)
    assert (await client.get(url)).json()['data'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('qtype', [4, 5])
@pytest.mark.parametrize('answer', [[None], [True], [{}], ['', '']])
async def test_text_answer_list_cannot_turn_empty_or_nontext_items_into_an_answer(client, auth_headers, qtype, answer):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    response = await client.put(f"/api/questions/{original['id']}", headers=auth_headers,
        json={'type': qtype, 'answer': answer})
    assert response.status_code == 422
    assert (await client.get(f"/api/questions/{original['id']}")).json()['data'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('answer', ['A、C', ['A、C'], 'B. 不对应乙'])
async def test_single_choice_prefix_cannot_discard_an_unmatched_remainder(client, auth_headers, method, answer):
    subject = await create_test_subject(client, headers=auth_headers)
    payload = {'type': 1, 'subject_id': subject['id'], 'content': '复核单选', 'options': ['甲', '乙', '丙'], 'answer': answer}
    if method == 'PUT':
        original = await create_test_question(client, subject['id'], headers=auth_headers, options=['甲', '乙', '丙'])
        url = f"/api/questions/{original['id']}"
    else:
        url = '/api/questions/'
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422
    if method == 'PUT':
        assert (await client.get(url)).json()['data'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('answer', [['A', 'A'], 'AA', ['A', '甲'], ['甲', '甲']])
async def test_multi_choice_rejects_repeated_logical_options(client, auth_headers, method, answer):
    subject = await create_test_subject(client, headers=auth_headers)
    payload = {'type': 2, 'subject_id': subject['id'], 'content': '重复答案题', 'options': ['甲', '乙', '丙'], 'answer': answer}
    if method == 'PUT':
        original = await create_test_question(client, subject['id'], headers=auth_headers, options=['甲', '乙', '丙'])
        url = f"/api/questions/{original['id']}"
    else:
        url = '/api/questions/'
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422
    if method == 'PUT':
        assert (await client.get(url)).json()['data'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('answer', [['A', '丙'], ['甲', 'C'], ['甲', '丙']])
async def test_accepted_multi_answers_can_be_graded_by_ordinary_letter_selection(client, auth_headers, method, answer):
    subject = await create_test_subject(client, headers=auth_headers)
    payload = {'type': 2, 'subject_id': subject['id'], 'content': '混合历史答案', 'options': ['甲', '乙', '丙'], 'answer': answer}
    if method == 'PUT':
        original = await create_test_question(client, subject['id'], headers=auth_headers)
        url = f"/api/questions/{original['id']}"
    else:
        url = '/api/questions/'
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 200, response.text
    question_id = response.json()['data']['id']
    started = await client.post('/api/practice/start', headers=auth_headers,
        json={'mode': 'sequential', 'filters': {'subject_id': subject['id'], 'count': 1}})
    assert started.status_code == 200, started.text
    session = started.json()['data']['session']['id']
    result = await client.post(f'/api/practice/session/{session}/answer', headers=auth_headers,
        json={'question_id': question_id, 'answer': ['A', 'C']})
    assert result.status_code == 200, result.text
    assert result.json()['data']['is_correct'] is True


@pytest.mark.asyncio
async def test_mixed_answer_requires_unambiguous_full_text_instead_of_guessing_an_option(client, auth_headers):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers,
        options=['甲', '甲', '丙'], answer='B')
    url = f"/api/questions/{original['id']}"
    response = await client.put(url, headers=auth_headers, json={'type': 2, 'answer': ['B', '甲']})
    assert response.status_code == 422
    assert (await client.get(url)).json()['data'] == original
