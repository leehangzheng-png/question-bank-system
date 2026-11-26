"""Repeated HTTP cancellation must settle the actual queue worker."""
import asyncio
import pytest
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, headers, body
from tests.export_scheduler_support import wait_handle


@pytest.mark.asyncio
@pytest.mark.parametrize('task_client', [True], indirect=True)
async def test_repeated_http_cancel_reaps_worker_before_followup(task_client):
    request = asyncio.create_task(task_client.post('/api/v1/exports/',
        json={'format': 'csv', 'question_ids': [1]}, headers=headers()))
    handle = await wait_handle(task_client.environment)
    request.cancel()
    await asyncio.sleep(0.01)
    request.cancel()
    result = await asyncio.gather(request, return_exceptions=True)
    assert isinstance(result[0], asyncio.CancelledError)
    assert not task_client.environment.runtime.is_identity_alive(handle.identity)
    assert task_client.environment.coordinator.active_background_tasks == 0
    response = await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    assert response.status_code == 202
    followup = await wait_handle(task_client.environment)
    assert followup.identity.runtime_token != handle.identity.runtime_token
    assert task_client.environment.runtime.is_identity_alive(followup.identity)
