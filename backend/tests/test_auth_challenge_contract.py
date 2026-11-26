"""UI09: real HTTP statuses distinguish account expiry and public share challenges."""
import hashlib
from datetime import timedelta

from app.models.share_link import ShareLink
from app.services.auth_service import create_access_token
from tests.conftest import create_test_question, create_test_subject


async def test_public_share_challenges_do_not_require_or_invalidate_account(client, db_session, auth_headers):
    subject = await create_test_subject(client, 'UI09', headers=auth_headers)
    question = await create_test_question(client, subject['id'], headers=auth_headers)
    db_session.add(ShareLink(question_id=question['id'], token='ui09-challenge',
        password_hash=hashlib.sha256(b'correct').hexdigest()))
    await db_session.flush()
    locked = await client.get('/api/share/ui09-challenge')
    assert locked.status_code == 200 and locked.json()['data']['need_password']
    missing = await client.post('/api/share/ui09-challenge/verify', json={'password': ''})
    wrong = await client.post('/api/share/ui09-challenge/verify', json={'password': 'wrong'})
    assert missing.status_code == 401 and missing.json()['code'] == 401
    assert wrong.status_code == 403 and wrong.json()['code'] == 403
    assert (await client.get('/api/v1/auth/me', headers=auth_headers)).status_code == 200
    accepted = await client.post('/api/share/ui09-challenge/verify', json={'password': 'correct'})
    assert accepted.status_code == 200 and accepted.json()['data']['id'] == question['id']


async def test_expired_account_and_wrong_login_are_401(client, test_user):
    token = create_access_token({'sub': test_user.username, 'role': test_user.role},
                                expires_delta=timedelta(seconds=-10))
    expired = await client.get('/api/v1/auth/me', headers={'Authorization': f'Bearer {token}'})
    wrong = await client.post('/api/v1/auth/login', json={'username': test_user.username, 'password': 'wrong'})
    assert expired.status_code == wrong.status_code == 401
    assert expired.json()['data'] is None and wrong.json()['data'] is None
