"""Authenticated HTTP lifecycles use a migrated file DB and actual worker."""
import asyncio
from datetime import timedelta
import json
from uuid import uuid4
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from app.database import get_db
from app.main import app
from app.models.export_task import ExportTask
from app.services.auth_service import create_access_token
from app.services.export_tasks.service import ExportTaskService
from tests.export_task_support import export_db
from tests.export_scheduler_support import setup_scheduler, wait_handle
from tests.test_export_task_admission import now


def headers(user=1):
    return {'Authorization': 'Bearer ' + create_access_token({'sub': f'test-{user}'})}


def body(**overrides):
    return {'request_id': str(uuid4()), 'format': 'json',
            'selection': {'scope': 'selected', 'question_ids': [1, 2]}, **overrides}


@pytest_asyncio.fixture
async def task_client(export_db, tmp_path, monkeypatch, request):
    parameter = getattr(request, 'param', False)
    options = parameter if isinstance(parameter, dict) else {'probe': parameter}
    environment = setup_scheduler(export_db, tmp_path, monkeypatch, probe=options.get('probe', False), **options.get('limits', {}))
    service = ExportTaskService(environment.repository, export_db.factory, environment.files,
                                environment.coordinator, environment.scheduler.limits)
    monkeypatch.setattr(app.state, 'export_scheduler', environment.scheduler, raising=False)
    monkeypatch.setattr(app.state, 'export_task_service', service, raising=False)
    async def override_db():
        async with export_db.factory() as db:
            yield db
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_db
    await environment.scheduler.start()
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url='http://tasks', timeout=20) as client:
            client.environment = environment
            yield client
    finally:
        await environment.scheduler.shutdown()
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous


async def completed(client, task_id):
    async with asyncio.timeout(15):
        while True:
            response = await client.get(f'/api/v1/exports/tasks/{task_id}', headers=headers())
            assert response.status_code == 200
            task = response.json()['data']
            if task['status'] == 'succeeded':
                return task
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_owner_only_task_lifecycle(task_client):
    created = await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    assert created.status_code == 202
    task = created.json()['data']
    task_id = task['id']
    for method, suffix in [('get', ''), ('post', '/cancel'), ('get', '/download')]:
        response = await getattr(task_client, method)(f'/api/v1/exports/tasks/{task_id}{suffix}', headers=headers(2))
        assert response.status_code == 404
    final = await completed(task_client, task_id)
    assert final['can_download'] is True
    download = await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())
    assert download.status_code == 200
    assert int(download.headers['content-length']) == len(download.content)
    assert [row['id'] for row in download.json()] == [1, 2]
    assert 'attachment' in download.headers['content-disposition']
    assert not task_client.environment.files._readers


@pytest.mark.asyncio
async def test_scopes_preview_auth_and_request_reuse(task_client):
    anonymous = await task_client.post('/api/v1/exports/preview-count', json={'scope': 'all'})
    assert anonymous.status_code == 401
    preview = await task_client.post('/api/v1/exports/preview-count', json={'scope': 'selected', 'question_ids': [2, 1, 2]}, headers=headers())
    assert preview.json()['data']['count'] == 2
    parameters = body(selection={'scope': 'filtered', 'filters': {'keyword': '测试题 501'}})
    created = await task_client.post('/api/v1/exports/tasks', json=parameters, headers=headers())
    assert created.status_code == 202
    assert created.json()['data']['total_count'] == 1
    retry = await task_client.post('/api/v1/exports/tasks', json=parameters, headers=headers())
    assert retry.json()['data']['id'] == created.json()['data']['id']
    changed = await task_client.post('/api/v1/exports/tasks', json={**parameters, 'format': 'csv'}, headers=headers())
    assert changed.status_code == 409
    all_tasks = await task_client.post('/api/v1/exports/tasks', json=body(selection={'scope': 'all'}), headers=headers())
    assert all_tasks.status_code == 413
    allowed = await task_client.post('/api/v1/exports/tasks', json=body(selection={'scope': 'selected', 'question_ids': list(range(1, 501))}), headers=headers())
    assert allowed.status_code == 202
    assert allowed.json()['data']['total_count'] == 500
    too_many = await task_client.post('/api/v1/exports/tasks', json=body(selection={'scope': 'selected', 'question_ids': list(range(1, 502))}), headers=headers())
    assert too_many.status_code == 413
    listing = await task_client.get('/api/v1/exports/tasks?page_size=1', headers=headers())
    assert listing.status_code == 200
    assert listing.json()['data']['total'] == 2
    assert len(listing.json()['data']['items']) == 1
    assert (await task_client.get('/api/v1/exports/tasks', headers=headers(2))).json()['data']['total'] == 0
    assert (await task_client.get('/api/v1/exports/tasks?page_size=51', headers=headers())).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [body(format='xml'), body(selection={'scope': 'selected', 'question_ids': []}),
    body(selection={'scope': 'all', 'question_ids': []}), body(selection={'scope': 'filtered'}),
    body(selection={'scope': 'selected', 'question_ids': [True]})])
async def test_invalid_task_input_is_422(task_client, payload):
    assert (await task_client.post('/api/v1/exports/tasks', json=payload, headers=headers())).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('task_client', [True], indirect=True)
async def test_cancel_capacity_and_unfinished_download(task_client):
    created = [await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers()) for _ in range(3)]
    assert all(response.status_code == 202 for response in created)
    assert (await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers())).status_code == 429
    task_id = created[0].json()['data']['id']
    handle = await wait_handle(task_client.environment)
    assert (await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())).status_code == 409
    cancel = await task_client.post(f'/api/v1/exports/tasks/{task_id}/cancel', headers=headers())
    assert cancel.status_code == 202
    repeated = await task_client.post(f'/api/v1/exports/tasks/{task_id}/cancel', headers=headers())
    assert repeated.status_code in (200, 202)
    async with asyncio.timeout(5):
        while (await task_client.environment.repository.get_owned(1, task_id)).status != 'cancelled':
            await asyncio.sleep(0.05)
    assert not task_client.environment.runtime.is_identity_alive(handle.identity)
    assert (await task_client.get('/api/v1/exports/tasks/' + '0' * 32, headers=headers())).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize('task_client', [{'probe': True, 'limits': {'timeout_seconds': 2}}], indirect=True)
async def test_legacy_timeout_returns_504_after_real_exit(task_client):
    request = asyncio.create_task(task_client.post('/api/v1/exports/', json={'format': 'csv', 'question_ids': [1]}, headers=headers()))
    handle = await wait_handle(task_client.environment)
    response = await request
    assert response.status_code == 504
    assert not task_client.environment.runtime.is_identity_alive(handle.identity)


@pytest.mark.asyncio
async def test_expired_download_is_410(task_client, export_db):
    created = await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    assert created.status_code == 202
    task_id = created.json()['data']['id']
    await completed(task_client, task_id)
    async with export_db.factory.begin() as db:
        await db.execute(update(ExportTask).where(ExportTask.id == task_id).values(expires_at=now() - timedelta(seconds=1)))
    response = await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())
    assert response.status_code == 410
    status = (await task_client.get(f'/api/v1/exports/tasks/{task_id}', headers=headers())).json()['data']
    assert status['status'] == status['phase'] == 'expired'
    assert status['can_download'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['complete', 'disconnect', 'send_failure'])
async def test_download_lease_lasts_until_outer_asgi_send_finishes(task_client, export_db, ending):
    response = await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    task_id = response.json()['data']['id']
    await completed(task_client, task_id)
    body_started, release_send = asyncio.Event(), asyncio.Event()
    disconnect = asyncio.Event()
    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
        'method': 'GET', 'scheme': 'http', 'path': f'/api/v1/exports/tasks/{task_id}/download',
        'query_string': b'', 'root_path': '', 'server': ('tasks', 80), 'client': ('127.0.0.1', 7777),
        'headers': [(b'authorization', headers()['Authorization'].encode())]}
    initial = True
    async def receive():
        nonlocal initial
        if initial:
            initial = False
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        await disconnect.wait()
        return {'type': 'http.disconnect'}
    async def send(message):
        if message['type'] == 'http.response.body' and message.get('body'):
            body_started.set()
            await release_send.wait()
            if ending == 'send_failure':
                raise OSError('injected transport send failure')
    transmission = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(body_started.wait(), 5)
        await asyncio.sleep(0.1)
        assert task_client.environment.files._readers.get(task_id) == 1
        async with export_db.factory.begin() as db:
            await db.execute(update(ExportTask).where(ExportTask.id == task_id).values(expires_at=now() - timedelta(seconds=1)))
        assert task_client.environment.files.cleanup(task_id) is False
        if ending == 'disconnect':
            # Starlette 1.x 只在"可取消的流式发送"上响应断连；这里 send 被测试
            # 自己卡住（模拟内核缓冲已满），不会因为断连被中断。放行发送后再断言
            # 租约不变量：发送结束前持有、结束后释放，且不因断连泄漏。
            disconnect.set()
            release_send.set()
            await asyncio.wait_for(transmission, 5)
        elif ending == 'send_failure':
            release_send.set()
            with pytest.raises(Exception):
                await asyncio.wait_for(transmission, 5)
        else:
            release_send.set()
            await asyncio.wait_for(transmission, 5)
        assert not task_client.environment.files._readers
        assert task_client.environment.files.cleanup(task_id) is True
    finally:
        release_send.set()
        disconnect.set()
        await asyncio.gather(transmission, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('task_client', [True], indirect=True)
async def test_legacy_disconnect_cancels_actual_worker(task_client):
    disconnect = asyncio.Event()
    sent_body = False
    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
        'method': 'POST', 'scheme': 'http', 'path': '/api/v1/exports/', 'raw_path': b'/api/v1/exports/',
        'query_string': b'', 'root_path': '', 'server': ('tasks', 80), 'client': ('127.0.0.1', 7777),
        'headers': [(b'content-type', b'application/json'),
                    (b'authorization', headers()['Authorization'].encode())]}
    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {'type': 'http.request', 'body': json.dumps({'format': 'csv', 'question_ids': [1]}).encode(), 'more_body': False}
        await disconnect.wait()
        return {'type': 'http.disconnect'}
    async def send(message):
        pass
    request = asyncio.create_task(app(scope, receive, send))
    try:
        handle = await wait_handle(task_client.environment)
        assert task_client.environment.runtime.is_identity_alive(handle.identity)
        disconnect.set()
        await asyncio.wait_for(request, 10)
        assert not task_client.environment.runtime.is_identity_alive(handle.identity)
        assert task_client.environment.coordinator.active_background_tasks == 0
    finally:
        disconnect.set()
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)
