"""收藏夹 API 测试：夹 CRUD、收藏幂等、备注/排序、私有性、删题级联。"""
import pytest

from app.models.user import User
from app.services.auth_service import hash_password
from tests.conftest import create_test_question, create_test_subject


async def _folder(client, headers, name='默认收藏', note=None):
    resp = await client.post('/api/favorites/folders', json={'name': name, 'note': note}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()['data']


async def _second_user_headers(client, db_session, username='other'):
    user = User(username=username, password_hash=hash_password('other-pass-123456'), role='user')
    db_session.add(user)
    await db_session.flush()
    resp = await client.post('/api/auth/login',
                             json={'username': username, 'password': 'other-pass-123456'})
    assert resp.status_code == 200, resp.text
    token = resp.json()['data']['token']['access_token']
    return {'Authorization': f'Bearer {token}'}


@pytest.mark.asyncio
async def test_folder_crud_and_counts(client, auth_headers):
    created = await _folder(client, auth_headers, '易错题', note='每周复盘')
    assert created['name'] == '易错题'
    assert created['note'] == '每周复盘'
    assert created['items_count'] == 0

    listed = (await client.get('/api/favorites/folders', headers=auth_headers)).json()['data']
    assert [row['name'] for row in listed] == ['易错题']

    renamed = await client.patch(f"/api/favorites/folders/{created['id']}",
                                 json={'name': '易错题·改', 'note': '每周复盘（改）'}, headers=auth_headers)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()['data']['name'] == '易错题·改'
    assert renamed.json()['data']['note'] == '每周复盘（改）'

    deleted = await client.delete(f"/api/favorites/folders/{created['id']}", headers=auth_headers)
    assert deleted.status_code == 200
    assert (await client.get('/api/favorites/folders', headers=auth_headers)).json()['data'] == []


@pytest.mark.asyncio
async def test_duplicate_folder_name_is_rejected(client, auth_headers):
    await _folder(client, auth_headers, '重名夹')
    resp = await client.post('/api/favorites/folders', json={'name': '重名夹'}, headers=auth_headers)
    assert resp.status_code == 409, resp.text
    assert '同名' in resp.json()['msg']


@pytest.mark.asyncio
async def test_add_and_remove_item_is_idempotent(client, auth_headers):
    subject = await create_test_subject(client, name='收藏科目', headers=auth_headers)
    question = await create_test_question(client, subject['id'], content='收藏题干', headers=auth_headers)
    folder = await _folder(client, auth_headers)

    first = await client.post('/api/favorites/items',
                              json={'folder_id': folder['id'], 'question_id': question['id'], 'note': '第一遍'},
                              headers=auth_headers)
    assert first.status_code == 200, first.text
    assert first.json()['data']['created'] is True

    second = await client.post('/api/favorites/items',
                               json={'folder_id': folder['id'], 'question_id': question['id'], 'note': '更新备注'},
                               headers=auth_headers)
    assert second.status_code == 200, second.text
    assert second.json()['data']['created'] is False
    assert second.json()['data']['note'] == '更新备注'
    assert second.json()['msg'] == '已在收藏夹中'

    items = (await client.get(f"/api/favorites/folders/{folder['id']}/items", headers=auth_headers)).json()['data']
    assert items['total'] == 1
    row = items['items'][0]
    assert row['question_id'] == question['id']
    assert row['content'] == '收藏题干'
    assert row['subject_name'] == '收藏科目'
    assert row['note'] == '更新备注'

    removed = await client.delete(f"/api/favorites/items/{folder['id']}/{question['id']}", headers=auth_headers)
    assert removed.status_code == 200
    items = (await client.get(f"/api/favorites/folders/{folder['id']}/items", headers=auth_headers)).json()['data']
    assert items['total'] == 0
    again = await client.delete(f"/api/favorites/items/{folder['id']}/{question['id']}", headers=auth_headers)
    assert again.status_code == 404


@pytest.mark.asyncio
async def test_folders_and_items_are_private(client, auth_headers, db_session):
    subject = await create_test_subject(client, name='私有科目', headers=auth_headers)
    question = await create_test_question(client, subject['id'], content='私有题干', headers=auth_headers)
    folder = await _folder(client, auth_headers, '我的夹')
    await client.post('/api/favorites/items',
                      json={'folder_id': folder['id'], 'question_id': question['id']}, headers=auth_headers)

    other = await _second_user_headers(client, db_session)
    assert (await client.get('/api/favorites/folders', headers=other)).json()['data'] == []
    assert (await client.get(f"/api/favorites/folders/{folder['id']}/items", headers=other)).status_code == 404
    assert (await client.patch(f"/api/favorites/folders/{folder['id']}", json={'name': 'x'},
                               headers=other)).status_code == 404
    assert (await client.delete(f"/api/favorites/folders/{folder['id']}", headers=other)).status_code == 404
    assert (await client.post('/api/favorites/items',
                              json={'folder_id': folder['id'], 'question_id': question['id']},
                              headers=other)).status_code == 404
    status = (await client.get(f'/api/favorites/status?question_ids={question["id"]}',
                               headers=other)).json()['data']
    assert status == []


@pytest.mark.asyncio
async def test_reorder_and_item_note(client, auth_headers):
    subject = await create_test_subject(client, name='排序科目', headers=auth_headers)
    ids = []
    for index in range(3):
        q = await create_test_question(client, subject['id'], content=f'排序题 {index}', headers=auth_headers)
        ids.append(q['id'])
    folder = await _folder(client, auth_headers, '排序夹')
    item_ids = []
    for qid in ids:
        resp = await client.post('/api/favorites/items',
                                 json={'folder_id': folder['id'], 'question_id': qid}, headers=auth_headers)
        item_ids.append(resp.json()['data']['id'])

    reversed_ids = list(reversed(item_ids))
    resp = await client.post('/api/favorites/items/reorder',
                             json={'folder_id': folder['id'], 'item_ids': reversed_ids}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    rows = (await client.get(f"/api/favorites/folders/{folder['id']}/items", headers=auth_headers)).json()['data']['items']
    assert [row['question_id'] for row in rows] == list(reversed(ids))

    patched = await client.patch(f'/api/favorites/items/{item_ids[1]}', json={'note': '重点看这个'},
                                 headers=auth_headers)
    assert patched.status_code == 200, patched.text
    assert patched.json()['data']['note'] == '重点看这个'

    bad = await client.post('/api/favorites/items/reorder',
                            json={'folder_id': folder['id'], 'item_ids': [item_ids[0], 999999]},
                            headers=auth_headers)
    assert bad.status_code == 404


@pytest.mark.asyncio
async def test_reorder_on_a_later_page_leaves_earlier_pages_in_place(client, auth_headers):
    """一页 20 条、共 25 条：在第 2 页里排序不许搅乱第 1 页，也不许把该页顶到全夹前面。"""
    subject = await create_test_subject(client, name='跨页排序科目', headers=auth_headers)
    folder = await _folder(client, auth_headers, '跨页排序夹')
    for index in range(25):
        question = await create_test_question(client, subject['id'], content=f'跨页排序题 {index}',
                                              headers=auth_headers)
        resp = await client.post('/api/favorites/items',
                                 json={'folder_id': folder['id'], 'question_id': question['id']},
                                 headers=auth_headers)
        assert resp.status_code == 200, resp.text

    async def page_ids(number: int, size: int = 20) -> list[int]:
        rows = (await client.get(
            f"/api/favorites/folders/{folder['id']}/items?page={number}&page_size={size}",
            headers=auth_headers)).json()['data']['items']
        return [row['id'] for row in rows]

    first_before = await page_ids(1)
    second_before = await page_ids(2)
    assert len(first_before) == 20 and len(second_before) == 5

    reordered = list(reversed(second_before))
    resp = await client.post('/api/favorites/items/reorder',
                             json={'folder_id': folder['id'], 'item_ids': reordered},
                             headers=auth_headers)
    assert resp.status_code == 200, resp.text

    assert await page_ids(1) == first_before, '第 2 页排序不得改动第 1 页的顺序与位置'
    assert await page_ids(2) == reordered, '第 2 页自己的新顺序要生效'
    assert [row['id'] for row in (await client.get(
        f"/api/favorites/folders/{folder['id']}/items?page=1&page_size=100",
        headers=auth_headers)).json()['data']['items']] == first_before + reordered


@pytest.mark.asyncio
async def test_reorder_keeps_other_pages_when_sort_values_are_duplicated(client, auth_headers):
    """PATCH 允许把 sort 改成同一个值；重复槽位下排序也只许动提交的这一页。"""
    subject = await create_test_subject(client, name='重复槽位科目', headers=auth_headers)
    folder = await _folder(client, auth_headers, '重复槽位夹')
    for index in range(12):
        question = await create_test_question(client, subject['id'], content=f'重复槽位题 {index}',
                                              headers=auth_headers)
        created = await client.post('/api/favorites/items',
                                    json={'folder_id': folder['id'], 'question_id': question['id']},
                                    headers=auth_headers)
        assert created.status_code == 200, created.text
        patched = await client.patch(f"/api/favorites/items/{created.json()['data']['id']}",
                                     json={'sort': 0}, headers=auth_headers)
        assert patched.status_code == 200, patched.text

    async def page_ids(number: int, size: int = 10) -> list[int]:
        rows = (await client.get(
            f"/api/favorites/folders/{folder['id']}/items?page={number}&page_size={size}",
            headers=auth_headers)).json()['data']['items']
        return [row['id'] for row in rows]

    first_before = await page_ids(1)
    second_before = await page_ids(2)
    assert len(first_before) == 10 and len(second_before) == 2

    resp = await client.post('/api/favorites/items/reorder',
                             json={'folder_id': folder['id'], 'item_ids': list(reversed(first_before))},
                             headers=auth_headers)
    assert resp.status_code == 200, resp.text

    assert await page_ids(1) == list(reversed(first_before))
    assert await page_ids(2) == second_before, '重复 sort 值下，未提交的第二页也不许被移动'


@pytest.mark.asyncio
async def test_status_lists_folder_ids(client, auth_headers):
    subject = await create_test_subject(client, name='状态科目', headers=auth_headers)
    q1 = await create_test_question(client, subject['id'], content='状态题一', headers=auth_headers)
    q2 = await create_test_question(client, subject['id'], content='状态题二', headers=auth_headers)
    folder_a = await _folder(client, auth_headers, '夹A')
    folder_b = await _folder(client, auth_headers, '夹B')
    for folder in (folder_a, folder_b):
        await client.post('/api/favorites/items',
                          json={'folder_id': folder['id'], 'question_id': q1['id']}, headers=auth_headers)
    await client.post('/api/favorites/items',
                      json={'folder_id': folder_b['id'], 'question_id': q2['id']}, headers=auth_headers)

    rows = (await client.get(f'/api/favorites/status?question_ids={q1["id"]},{q2["id"]},424242',
                             headers=auth_headers)).json()['data']
    by_question = {row['question_id']: row['folder_ids'] for row in rows}
    assert set(by_question[q1['id']]) == {folder_a['id'], folder_b['id']}
    assert by_question[q2['id']] == [folder_b['id']]
    assert 424242 not in by_question


@pytest.mark.asyncio
async def test_deleting_question_removes_favorite_item(client, auth_headers):
    subject = await create_test_subject(client, name='级联科目', headers=auth_headers)
    question = await create_test_question(client, subject['id'], content='待删除题', headers=auth_headers)
    folder = await _folder(client, auth_headers, '级联夹')
    await client.post('/api/favorites/items',
                      json={'folder_id': folder['id'], 'question_id': question['id']}, headers=auth_headers)

    deleted = await client.delete(f"/api/questions/{question['id']}", headers=auth_headers)
    assert deleted.status_code == 200, deleted.text
    rows = (await client.get(f"/api/favorites/folders/{folder['id']}/items", headers=auth_headers)).json()['data']
    assert rows['total'] == 0
    status = (await client.get(f'/api/favorites/status?question_ids={question["id"]}',
                               headers=auth_headers)).json()['data']
    assert status == []


@pytest.mark.asyncio
async def test_favoriting_missing_question_is_rejected(client, auth_headers):
    folder = await _folder(client, auth_headers, '空夹')
    resp = await client.post('/api/favorites/items',
                             json={'folder_id': folder['id'], 'question_id': 987654}, headers=auth_headers)
    assert resp.status_code == 404, resp.text
