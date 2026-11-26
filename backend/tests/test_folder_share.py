"""收藏夹分享：公开只读、密码门禁、答案默认隐藏、撤销与过期。"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.favorite import FavoriteFolderShare
from app.models.user import User
from app.services.auth_service import hash_password
from tests.conftest import create_test_question, create_test_subject


async def _folder_with_questions(client, headers, name='分享夹'):
    subject = await create_test_subject(client, name='分享科目', headers=headers)
    first = await create_test_question(client, subject['id'], content='分享题一', answer='A', headers=headers)
    second = await create_test_question(client, subject['id'], content='分享题二', answer='B',
                                        explanation='第二题解析', headers=headers)
    folder = (await client.post('/api/favorites/folders', json={'name': name}, headers=headers)).json()['data']
    for question in (first, second):
        resp = await client.post('/api/favorites/items',
                                 json={'folder_id': folder['id'], 'question_id': question['id'],
                                       'note': '夹内备注'}, headers=headers)
        assert resp.status_code == 200, resp.text
    return folder, first, second


@pytest.mark.asyncio
async def test_share_requires_owner_and_lists_questions(client, auth_headers, db_session):
    folder, _, _ = await _folder_with_questions(client, auth_headers)
    created = await client.post(f"/api/favorites/folders/{folder['id']}/share", json={}, headers=auth_headers)
    assert created.status_code == 200, created.text
    token = created.json()['data']['token']
    assert created.json()['data']['password_protected'] is False

    meta = await client.get(f'/api/share/folder/{token}')
    assert meta.status_code == 200, meta.text
    assert meta.json()['data']['name'] == '分享夹'
    assert meta.json()['data']['count'] == 2
    assert meta.json()['data']['need_password'] is False

    other = User(username='share-other', password_hash=hash_password('other-pass-123456'), role='user')
    db_session.add(other)
    await db_session.flush()
    login = await client.post('/api/auth/login',
                              json={'username': 'share-other', 'password': 'other-pass-123456'})
    headers = {'Authorization': 'Bearer ' + login.json()['data']['token']['access_token']}
    assert (await client.get(f"/api/favorites/folders/{folder['id']}/share", headers=headers)).status_code == 404
    assert (await client.post(f"/api/favorites/folders/{folder['id']}/share", json={},
                              headers=headers)).status_code == 404


@pytest.mark.asyncio
async def test_answers_are_hidden_until_reveal(client, auth_headers):
    folder, _, second = await _folder_with_questions(client, auth_headers)
    token = (await client.post(f"/api/favorites/folders/{folder['id']}/share", json={},
                               headers=auth_headers)).json()['data']['token']

    hidden = (await client.get(f'/api/share/folder/{token}/items')).json()['data']
    assert hidden['total'] == 2
    assert all(item['answer'] is None for item in hidden['items'])
    assert all(item['explanation'] is None for item in hidden['items'])
    assert hidden['items'][0]['content'] == '分享题一'
    assert hidden['items'][0]['images'] is None

    revealed = (await client.get(f'/api/share/folder/{token}/items?reveal=true')).json()['data']
    row = next(item for item in revealed['items'] if item['question_id'] == second['id'])
    assert row['answer'] == 'B'
    assert row['explanation'] == '第二题解析'


@pytest.mark.asyncio
async def test_password_gate_and_access_token(client, auth_headers):
    folder, _, _ = await _folder_with_questions(client, auth_headers, '加密夹')
    created = await client.post(f"/api/favorites/folders/{folder['id']}/share",
                                json={'password': 'share-pw-123456', 'expire_hours': 2},
                                headers=auth_headers)
    data = created.json()['data']
    token = data['token']
    assert data['password_protected'] is True
    assert data['expires_at']

    meta = (await client.get(f'/api/share/folder/{token}')).json()['data']
    assert meta['need_password'] is True

    assert (await client.get(f'/api/share/folder/{token}/items')).status_code == 401
    wrong = await client.post(f'/api/share/folder/{token}/verify', json={'password': 'nope'})
    assert wrong.status_code == 403
    ok = await client.post(f'/api/share/folder/{token}/verify', json={'password': 'share-pw-123456'})
    assert ok.status_code == 200, ok.text
    access = ok.json()['data']['access_token']

    items = (await client.get(f'/api/share/folder/{token}/items?reveal=true&access={access}')).json()['data']
    assert items['total'] == 2
    assert items['items'][0]['answer'] is not None
    assert (await client.get(f'/api/share/folder/{token}/items?access=bad.token')).status_code == 401


@pytest.mark.asyncio
async def test_revoke_and_delete_folder_remove_share(client, auth_headers):
    folder, _, _ = await _folder_with_questions(client, auth_headers, '撤销夹')
    token = (await client.post(f"/api/favorites/folders/{folder['id']}/share", json={},
                               headers=auth_headers)).json()['data']['token']
    assert (await client.get(f'/api/share/folder/{token}')).status_code == 200

    revoked = await client.delete(f"/api/favorites/folders/{folder['id']}/share", headers=auth_headers)
    assert revoked.status_code == 200
    assert (await client.get(f'/api/share/folder/{token}')).status_code == 404

    token2 = (await client.post(f"/api/favorites/folders/{folder['id']}/share", json={},
                                headers=auth_headers)).json()['data']['token']
    assert (await client.delete(f"/api/favorites/folders/{folder['id']}", headers=auth_headers)).status_code == 200
    assert (await client.get(f'/api/share/folder/{token2}')).status_code == 404


@pytest.mark.asyncio
async def test_expired_share_returns_gone(client, auth_headers, db_session):
    folder, _, _ = await _folder_with_questions(client, auth_headers, '过期夹')
    token = (await client.post(f"/api/favorites/folders/{folder['id']}/share", json={'expire_hours': 1},
                               headers=auth_headers)).json()['data']['token']
    share = await db_session.scalar(select(FavoriteFolderShare).where(FavoriteFolderShare.token == token))
    share.expires_at = datetime.utcnow() - timedelta(minutes=1)
    await db_session.flush()
    assert (await client.get(f'/api/share/folder/{token}')).status_code == 410
    assert (await client.get(f'/api/share/folder/{token}/items')).status_code == 410
