"""DATA-08: final image references are checked before normal CRUD writes."""
from pathlib import Path

import pytest

from app.config import settings
from app.services.image_service import image_service
from tests.conftest import create_test_question, create_test_subject
from tests.image_fixtures import make_image


@pytest.fixture(autouse=True)
def uploads(tmp_path, monkeypatch):
    root = tmp_path / 'uploads'
    root.mkdir()
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(root))
    monkeypatch.setattr(image_service, '_upload_root', root)
    return root


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
async def test_missing_image_rejected_without_writing_any_question_fields(client, auth_headers, method):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    url = '/api/questions/' if method == 'POST' else f"/api/questions/{original['id']}"
    payload = {'content': '不得写入', 'images': ['q/999/missing.png']}
    if method == 'POST':
        payload.update(type=3, subject_id=subject['id'], answer=False)
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422, response.text
    assert (await client.get(f"/api/questions/{original['id']}")).json()['data'] == original
    assert (await client.get('/api/questions/')).json()['data']['total'] == 1


async def upload(client, headers, question_id, color='red'):
    response = await client.post(f'/api/images/upload/{question_id}', headers=headers,
        files={'file': ('diagram.png', make_image(color=color), 'image/png')})
    assert response.status_code == 200, response.text
    return response.json()['data']['path']


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('field', ['content', 'options', 'explanation'])
async def test_out_of_range_placeholder_rejected_in_each_text_field(client, auth_headers, method, field):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    image = await upload(client, auth_headers, original['id'])
    url = '/api/questions/' if method == 'POST' else f"/api/questions/{original['id']}"
    payload = {'images': [image], field: ['甲 {{img:1}}', '乙'] if field == 'options' else '越界 {{img:1}}'}
    if method == 'POST':
        payload = {'type': 1, 'subject_id': subject['id'], 'answer': 'A',
            'content': '新题', 'options': ['甲', '乙'], **payload}
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422, response.text
    assert (await client.get(f"/api/questions/{original['id']}")).json()['data'] == original
    assert (await client.get('/api/questions/')).json()['data']['total'] == 1
    assert (await client.get(f"/api/images/{original['id']}/{Path(image).name}", headers=auth_headers)).content == make_image()


@pytest.mark.asyncio
@pytest.mark.parametrize('marker', ['{{img:-1}}', '{{img:00}}', '{{img: 0}}', '{{img:abc}}', '{{img:}}', '{{img:0}'])
async def test_malformed_placeholder_cannot_save_an_unrenderable_image(client, auth_headers, marker):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    image = await upload(client, auth_headers, original['id'])
    url = f"/api/questions/{original['id']}"
    response = await client.put(url, headers=auth_headers, json={'images': [image], 'content': '图 ' + marker})
    assert response.status_code == 422, response.text
    assert (await client.get(url)).json()['data'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
async def test_valid_images_keep_exact_order_and_repeated_references_in_all_fields(client, auth_headers, method):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    if method == 'POST':
        draft=(await client.post('/api/images/drafts',headers=auth_headers,json={})).json()['data']['id']
        red=(await client.post(f'/api/images/drafts/{draft}/upload',headers=auth_headers,files={'file':('red.png',make_image(),'image/png')})).json()['data']['path']
        green=(await client.post(f'/api/images/drafts/{draft}/upload',headers=auth_headers,files={'file':('green.png',make_image(color='green'),'image/png')})).json()['data']['path']
    else:
        red = await upload(client, auth_headers, original['id'])
        green = await upload(client, auth_headers, original['id'], color='green')
    payload = {'type': 1, 'subject_id': subject['id'], 'answer': 'A',
        'images': [green, red], 'content': '图 {{img:0}} 又见 {{img:0}} 和 {{img:1}}',
        'options': ['甲 {{img:1}}', '乙 {{img:0}}'], 'explanation': '结论 {{img:1}} {{img:0}}'}
    url = '/api/questions/' if method == 'POST' else f"/api/questions/{original['id']}"
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 200, response.text
    stored = (await client.get(f"/api/questions/{response.json()['data']['id']}")).json()['data']
    for field in ('content', 'options', 'explanation'):
        assert stored[field] == payload[field]
    if method == 'PUT':
        assert stored['images'] == payload['images']
    else:
        assert all(path.startswith(f"q/{stored['id']}/") for path in stored['images'])
        actual=[(await client.get('/uploads/'+path)).content for path in stored['images']]
        assert actual == [make_image(color='green'),make_image()]
        assert len(stored['images'])==2


@pytest.mark.asyncio
async def test_omitted_images_preserved_and_clear_requires_final_texts_without_old_references(client, auth_headers):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    image = await upload(client, auth_headers, original['id'])
    url = f"/api/questions/{original['id']}"
    bound = await client.put(url, headers=auth_headers, json={'images': [image],
        'content': '原题 {{img:0}}', 'options': ['甲 {{img:0}}', '乙'], 'explanation': '解 {{img:0}}'})
    assert bound.status_code == 200, bound.text
    edited = await client.put(url, headers=auth_headers, json={'difficulty': 4})
    assert edited.status_code == 200, edited.text
    saved = (await client.get(url)).json()['data']
    assert saved['images'] == [image]
    rejected = await client.put(url, headers=auth_headers, json={'images': [], 'difficulty': 5})
    assert rejected.status_code == 422, rejected.text
    assert (await client.get(url)).json()['data'] == saved
    cleared = await client.put(url, headers=auth_headers, json={'images': [],
        'content': '无图题', 'options': ['甲', '乙'], 'explanation': None})
    assert cleared.status_code == 200, cleared.text
    current = (await client.get(url)).json()['data']
    assert current['images'] == [] and current['difficulty'] == 4
    assert (await client.get(f"/api/images/{original['id']}/{Path(image).name}", headers=auth_headers)).content == make_image()


@pytest.mark.asyncio
async def test_missing_historical_image_is_reported_and_can_be_explicitly_repaired(client, auth_headers, uploads):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    image = await upload(client, auth_headers, original['id'])
    url = f"/api/questions/{original['id']}"
    bound = await client.put(url, headers=auth_headers, json={'images': [image], 'content': '历史图 {{img:0}}'})
    assert bound.status_code == 200, bound.text
    saved = (await client.get(url)).json()['data']
    (uploads / image).unlink()
    rejected = await client.put(url, headers=auth_headers, json={'explanation': '不得静默去图'})
    assert rejected.status_code == 422, rejected.text
    assert (await client.get(url)).json()['data'] == saved
    repaired = await client.put(url, headers=auth_headers, json={'content': '人工确认无图', 'images': []})
    assert repaired.status_code == 200, repaired.text
    assert (await client.get(url)).json()['data']['images'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('kind', ['directory', 'symlink', 'parent-symlink'])
async def test_nonregular_or_symlink_image_is_rejected(client, auth_headers, uploads, tmp_path, method, kind):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    directory = uploads / 'q/999'
    directory.mkdir(parents=True)
    image = directory / 'diagram.png'
    if kind == 'directory':
        image.mkdir()
    else:
        import os
        outside = tmp_path / 'outside'
        outside.mkdir()
        (outside / 'diagram.png').write_bytes(make_image())
        try:
            if kind == 'symlink':
                os.symlink(outside / 'diagram.png', image)
            else:
                directory.rmdir()
                os.symlink(outside, directory, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f'symlink privilege unavailable: {exc}')
    payload = {'images': ['q/999/diagram.png'], 'content': '图 {{img:0}}'}
    if method == 'POST':
        payload.update(type=3, subject_id=subject['id'], answer=True)
    url = '/api/questions/' if method == 'POST' else f"/api/questions/{original['id']}"
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422, response.text
    assert (await client.get(f"/api/questions/{original['id']}")).json()['data'] == original
    assert (await client.get('/api/questions/')).json()['data']['total'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['content', 'options', 'explanation'])
async def test_huge_placeholder_is_validation_error_instead_of_integer_conversion_failure(client, auth_headers, field):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    marker = '{{img:' + '9' * 5000 + '}}'
    payload = {field: ['甲 ' + marker, '乙'] if field == 'options' else marker}
    url = f"/api/questions/{original['id']}"
    response = await client.put(url, headers=auth_headers, json=payload)
    assert response.status_code == 422, response.text
    assert (await client.get(url)).json()['data'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['POST', 'PUT'])
@pytest.mark.parametrize('images', [None, []])
async def test_placeholder_requires_an_image_even_for_empty_or_null_lists(client, auth_headers, method, images):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    payload = {'content': '图 {{img:0}}', 'images': images}
    if method == 'POST':
        payload.update(type=3, subject_id=subject['id'], answer=False)
    url = '/api/questions/' if method == 'POST' else f"/api/questions/{original['id']}"
    response = await client.request(method, url, headers=auth_headers, json=payload)
    assert response.status_code == 422, response.text
    assert (await client.get('/api/questions/')).json()['data']['total'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('images', [None, []])
async def test_image_free_question_preserves_nullable_historical_image_shape(client, auth_headers, images):
    subject = await create_test_subject(client, headers=auth_headers)
    response = await client.post('/api/questions/', headers=auth_headers,
        json={'type': 3, 'subject_id': subject['id'], 'content': '普通无图题', 'answer': False, 'images': images})
    assert response.status_code == 200, response.text
    question = (await client.get(f"/api/questions/{response.json()['data']['id']}")).json()['data']
    assert question['images'] == images


@pytest.mark.asyncio
@pytest.mark.parametrize('images', [None, []])
async def test_partial_update_keeps_each_historical_image_free_shape(client, auth_headers, images):
    subject = await create_test_subject(client, headers=auth_headers)
    response = await client.post('/api/questions/', headers=auth_headers, json={
        'type': 3, 'subject_id': subject['id'], 'content': '无图旧题', 'answer': False, 'images': images})
    assert response.status_code == 200, response.text
    url = f"/api/questions/{response.json()['data']['id']}"
    updated = await client.put(url, headers=auth_headers, json={'explanation': '新解析'})
    assert updated.status_code == 200, updated.text
    stored = (await client.get(url)).json()['data']
    assert stored['images'] == images and stored['explanation'] == '新解析' and stored['answer'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('include_text', [False, True])
async def test_missing_saved_image_can_be_repaired_with_a_new_real_upload(client, auth_headers, uploads, include_text):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    old = await upload(client, auth_headers, original['id'])
    url = f"/api/questions/{original['id']}"
    bound = await client.put(url, headers=auth_headers, json={'images': [old],
        'content': '旧图 {{img:0}}', 'options': ['甲 {{img:0}}', '乙'], 'explanation': '解 {{img:0}}'})
    assert bound.status_code == 200, bound.text
    (uploads / old).unlink()
    new = await upload(client, auth_headers, original['id'], color='green')
    payload = {'images': [new]}
    if include_text:
        payload['content'] = '新图 {{img:0}}'
    repaired = await client.put(url, headers=auth_headers, json=payload)
    assert repaired.status_code == 200, repaired.text
    stored = (await client.get(url)).json()['data']
    assert stored['images'] == [new]
    assert stored['content'] == ('新图 {{img:0}}' if include_text else '旧图 {{img:0}}')
    assert stored['options'] == ['甲 {{img:0}}', '乙'] and stored['explanation'] == '解 {{img:0}}'
    assert (await client.get(f"/api/images/{original['id']}/{Path(new).name}")).content == make_image(color='green')
