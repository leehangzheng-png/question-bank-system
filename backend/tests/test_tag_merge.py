"""标签治理：候选识别、合并、撤销与权限。"""
import pytest

from app.services.auth_service import create_access_token
from tests.conftest import create_test_question, create_test_subject, create_test_tag


async def tag_with_questions(client, headers, name, count, subject_id):
    tag = await create_test_tag(client, name=name, headers=headers)
    for index in range(count):
        await create_test_question(client, subject_id=subject_id,
            content=f'{name} 的题目 {index}', headers=headers, tag_ids=[tag['id']])
    return tag


@pytest.mark.asyncio
async def test_candidates_group_normalized_names_and_similar_names(client, auth_headers):
    subject = await create_test_subject(client, name='候选科目', headers=auth_headers)
    await tag_with_questions(client, auth_headers, '知识点:候选函数', 3, subject['id'])
    await tag_with_questions(client, auth_headers, '知识点：候选函数', 1, subject['id'])   # 全角冒号
    await tag_with_questions(client, auth_headers, '知识点:候选函数的图象', 2, subject['id'])
    await tag_with_questions(client, auth_headers, '知识点:候选函数图象', 5, subject['id'])

    response = await client.get('/api/tags/merge-candidates', headers=auth_headers)
    assert response.status_code == 200, response.text
    candidates = response.json()['data']
    same = [item for item in candidates if item['reason'] == 'same_name']
    similar = [item for item in candidates if item['reason'] == 'similar']
    assert any({item['source']['name'], item['target']['name']} == {'知识点:候选函数', '知识点：候选函数'}
               for item in same), '归一化后同名的标签必须被列出来'
    assert any({item['source']['name'], item['target']['name']}
               == {'知识点:候选函数的图象', '知识点:候选函数图象'} for item in similar), '只差一个「的」的标签应判为相似'
    # 目标优先选题目多的那个，合并方向不会反
    pair = next(item for item in similar
                if {item['source']['name'], item['target']['name']} == {'知识点:候选函数的图象', '知识点:候选函数图象'})
    assert pair['target']['name'] == '知识点:候选函数图象' and pair['target']['count'] == 5


@pytest.mark.asyncio
async def test_merge_moves_questions_and_logs_what_moved(client, auth_headers):
    subject = await create_test_subject(client, name='合并科目', headers=auth_headers)
    source = await tag_with_questions(client, auth_headers, '知识点:合并前', 2, subject['id'])
    target = await tag_with_questions(client, auth_headers, '知识点:合并后', 1, subject['id'])
    shared = await create_test_question(client, subject_id=subject['id'], content='两边都有的题',
        headers=auth_headers, tag_ids=[source['id'], target['id']])

    response = await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': source['id'], 'target_id': target['id']})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['moved'] == 2, '只有目标里没有的那 2 道题需要搬（重复的那道不算）'
    assert data['log']['source_name'] == '知识点:合并前' and data['log']['moved_count'] == 2

    merged = (await client.get(f"/api/questions/?tag_id={target['id']}", headers=auth_headers)).json()['data']
    # 目标原有 1 题 + 共用 1 题 + 从 source 搬来 2 题 = 4（共用的那道不会重复插入）
    assert merged['total'] == 4, '目标标签应有原有题 + 搬来的 2 题'
    assert (await client.get(f"/api/tags/{source['id']}", headers=auth_headers)).status_code == 404
    assert any(item['id'] == shared['id'] for item in merged['items']), '两边都有的题不能被重复插入，也不能丢'


@pytest.mark.asyncio
async def test_merge_refuses_self_and_missing_tags(client, auth_headers):
    subject = await create_test_subject(client, name='合并异常', headers=auth_headers)
    tag = await tag_with_questions(client, auth_headers, '知识点:自合并', 1, subject['id'])
    assert (await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': tag['id'], 'target_id': tag['id']})).status_code == 400
    assert (await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': tag['id'], 'target_id': 999999})).status_code == 404


@pytest.mark.asyncio
async def test_undo_restores_the_tag_and_its_questions(client, auth_headers):
    subject = await create_test_subject(client, name='撤销科目', headers=auth_headers)
    source = await tag_with_questions(client, auth_headers, '知识点:待撤销', 2, subject['id'])
    target = await tag_with_questions(client, auth_headers, '知识点:撤销目标', 1, subject['id'])

    merged = (await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': source['id'], 'target_id': target['id']})).json()['data']
    log_id = merged['log']['id']

    records = (await client.get('/api/tags/merges', headers=auth_headers)).json()['data']
    assert records[0]['id'] == log_id and records[0]['undone_at'] is None

    undone = await client.post(f'/api/tags/merges/{log_id}/undo', headers=auth_headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()['data']['restored'] == 2

    tags = {item['name']: item['id'] for item in (await client.get('/api/tags/', headers=auth_headers)).json()['data']}
    assert '知识点:待撤销' in tags
    restored = (await client.get(f"/api/questions/?tag_id={tags['知识点:待撤销']}", headers=auth_headers)).json()['data']
    assert restored['total'] == 2, '撤销后原来的题必须重新挂回来'
    # 撤销只恢复被并掉的那一边，不把题从目标标签里摘掉（无法判断题意是否本来就该有两个标签）
    still = (await client.get(f"/api/questions/?tag_id={target['id']}", headers=auth_headers)).json()['data']
    assert still['total'] == 3

    assert (await client.post(f'/api/tags/merges/{log_id}/undo', headers=auth_headers)).status_code == 409


@pytest.mark.asyncio
async def test_undo_refuses_when_the_name_is_taken_again(client, auth_headers):
    subject = await create_test_subject(client, name='撤销冲突', headers=auth_headers)
    source = await tag_with_questions(client, auth_headers, '知识点:重名撤销', 1, subject['id'])
    target = await tag_with_questions(client, auth_headers, '知识点:重名目标', 1, subject['id'])
    log_id = (await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': source['id'], 'target_id': target['id']})).json()['data']['log']['id']

    await create_test_tag(client, name='知识点:重名撤销', headers=auth_headers)
    response = await client.post(f'/api/tags/merges/{log_id}/undo', headers=auth_headers)
    assert response.status_code == 409, response.text


@pytest.mark.asyncio
async def test_tag_merge_is_admin_only(client, db_session):
    from app.models.user import User
    user = User(username='tag-viewer', password_hash='x', role='viewer')
    db_session.add(user)
    await db_session.flush()
    token = create_access_token(data={'sub': user.username, 'role': user.role})
    headers = {'Authorization': 'Bearer ' + token}
    assert (await client.get('/api/tags/merge-candidates', headers=headers)).status_code == 403
    assert (await client.get('/api/tags/merges', headers=headers)).status_code == 403
    assert (await client.post('/api/tags/merge', headers=headers,
        json={'source_id': 1, 'target_id': 2})).status_code == 403


@pytest.mark.asyncio
async def test_undo_restores_questions_that_had_both_tags(client, auth_headers):
    """交集场景：合并时不必搬的题，撤销时也必须把源标签挂回去。"""
    subject = await create_test_subject(client, name='交集撤销科目', headers=auth_headers)
    source = await tag_with_questions(client, auth_headers, '知识点:交集源', 2, subject['id'])
    target = await tag_with_questions(client, auth_headers, '知识点:交集目标', 1, subject['id'])
    shared = await create_test_question(client, subject_id=subject['id'], content='两个标签都挂的题',
        headers=auth_headers, tag_ids=[source['id'], target['id']])

    merged = (await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': source['id'], 'target_id': target['id']})).json()['data']
    assert merged['moved'] == 2, '与目标重叠的那道题不需要搬'

    undone = await client.post(f"/api/tags/merges/{merged['log']['id']}/undo", headers=auth_headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()['data']['restored'] == 3, '源标签原有 3 道题，撤销后都得回到源标签'

    tags = {item['name']: item['id'] for item in (await client.get('/api/tags/', headers=auth_headers)).json()['data']}
    restored = (await client.get(f"/api/questions/?tag_id={tags['知识点:交集源']}", headers=auth_headers)).json()['data']
    assert restored['total'] == 3
    assert any(item['id'] == shared['id'] for item in restored['items']), '交集题的原始标签关系不能丢'


@pytest.mark.asyncio
async def test_undo_restores_source_tag_when_every_question_was_in_target(client, auth_headers):
    """源题全在目标里时 moved=0，撤销仍要把这些题挂回源标签，而不是恢复一个空标签。"""
    subject = await create_test_subject(client, name='全交集撤销科目', headers=auth_headers)
    source = await create_test_tag(client, name='知识点:全交集源', headers=auth_headers)
    target = await create_test_tag(client, name='知识点:全交集目标', headers=auth_headers)
    question = await create_test_question(client, subject_id=subject['id'], content='只挂这两个标签的题',
        headers=auth_headers, tag_ids=[source['id'], target['id']])

    merged = (await client.post('/api/tags/merge', headers=auth_headers,
        json={'source_id': source['id'], 'target_id': target['id']})).json()['data']
    assert merged['moved'] == 0, '源题都在目标里，没有需要搬的'

    undone = await client.post(f"/api/tags/merges/{merged['log']['id']}/undo", headers=auth_headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()['data']['restored'] == 1

    tags = {item['name']: item['id'] for item in (await client.get('/api/tags/', headers=auth_headers)).json()['data']}
    restored = (await client.get(f"/api/questions/?tag_id={tags['知识点:全交集源']}", headers=auth_headers)).json()['data']
    assert [item['id'] for item in restored['items']] == [question['id']]
