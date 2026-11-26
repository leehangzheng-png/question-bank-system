import pytest

from tests.test_exchange_import import exchange_env


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['/api', '/api/v1'])
async def test_exchange_api_admin_preview_confirm_and_replay(client, auth_headers, exchange_env, prefix):
    env = exchange_env
    files = {'file': ('library.qbank', env.payload, 'application/zip')}
    preview = await client.post(f'{prefix}/exchange/preview', headers=auth_headers, files=files)
    assert preview.status_code == 200, preview.text
    body = {'source_fingerprint': preview.json()['data']['source_fingerprint']}
    first = await client.post(f'{prefix}/exchange/confirm', headers=auth_headers, files=files, data=body)
    again = await client.post(f'{prefix}/exchange/confirm', headers=auth_headers, files=files, data=body)
    assert first.status_code == again.status_code == 200
    assert first.json()['data'] == again.json()['data']
    assert first.json()['data']['success'] == 6


@pytest.mark.asyncio
async def test_exchange_api_requires_admin(client, auth_headers, test_user, db_session, exchange_env):
    files = {'file': ('library.qbank', exchange_env.payload, 'application/zip')}
    assert (await client.post('/api/exchange/preview', files=files)).status_code == 401
    test_user.role = 'user'
    await db_session.flush()
    for endpoint in ('preview', 'confirm'):
        response = await client.post(f'/api/exchange/{endpoint}', headers=auth_headers, files=files,
            data={'source_fingerprint': exchange_env.digest})
        assert response.status_code == 403
    exchange_env.backup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/api/exchange/preview', '/api/v1/exchange/confirm/'])
async def test_exchange_upload_rejected_before_multipart_buffering(client, path):
    response = await client.post(path, content=b'', headers={'Content-Length': str(35 * 1024 * 1024)})
    assert response.status_code == 413, response.text
