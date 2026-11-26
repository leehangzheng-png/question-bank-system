"""Public API, real file database, protected processes and actual six-format readers."""
import asyncio
import csv
import io
from time import perf_counter
import pytest
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, headers, body, completed
from tests.export_scheduler_support import wait_handle
from app.services.export_tasks.runtime import ExportProcessRuntime


async def terminal(client, id):
    async with asyncio.timeout(10):
        while True:
            response = await client.get(f'/api/v1/exports/tasks/{id}', headers=headers())
            assert response.status_code == 200
            task = response.json()['data']
            if task['status'] not in ('queued', 'running', 'cancelling'):
                return task
            await asyncio.sleep(0.025)


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pptx'])
async def test_public_unsupported_image_fails_with_actionable_message_and_no_download(task_client, export_db, format):
    from pathlib import Path
    from PIL import Image
    from sqlalchemy import update
    from app.config import settings
    from app.models.question import Question
    image = Path(settings.UPLOAD_DIR) / 'q/1/valid.webp'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (16, 16), 'red').save(image, format='WEBP')
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(images=['q/1/valid.webp']))
    created = await task_client.post('/api/v1/exports/tasks', headers=headers(),
        json=body(format=format, selection={'scope': 'selected', 'question_ids': [1]}))
    assert created.status_code == 202
    id = created.json()['data']['id']
    result = await terminal(task_client, id)
    assert result['status'] == 'failed'
    assert result['error_code'] == 'image_rendering'
    assert result['error_message'] == '图片无法嵌入此格式，请转换为 PNG/JPEG 后重试'
    assert result['can_download'] is False
    download = await task_client.get(f'/api/v1/exports/tasks/{id}/download', headers=headers())
    assert download.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize('task_client', [True], indirect=True)
async def test_real_job_remains_cancelable_and_health_responsive(task_client, export_db, monkeypatch):
    client, environment = task_client, task_client.environment
    import app.database as database
    monkeypatch.setattr(database, 'engine', export_db.engine)
    response = await client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    assert response.status_code == 202
    id = response.json()['data']['id']
    handle = await wait_handle(environment)
    assert environment.runtime.is_identity_alive(handle.identity)
    started = perf_counter()
    health = await client.get('/api/health')
    assert perf_counter() - started < 2
    assert health.status_code == 200
    assert health.json()['data']['database'] == 'ok'
    assert health.json()['data']['status'] == 'ready'
    cancelled = await client.post(f'/api/v1/exports/tasks/{id}/cancel', headers=headers())
    assert cancelled.status_code == 202
    assert (await terminal(client, id))['status'] == 'cancelled'
    assert not environment.runtime.is_identity_alive(handle.identity)
    assert not environment.runtime.has_unconfirmed_processes
    assert environment.coordinator.active_background_tasks == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('task_client', [True], indirect=True)
@pytest.mark.parametrize('format', ['csv', 'json', 'xlsx', 'docx', 'pdf', 'pptx'])
async def test_six_formats_recover_after_interrupted_job(task_client, monkeypatch, format):
    client, environment = task_client, task_client.environment
    response = await client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    interrupted = response.json()['data']['id']
    handle = await wait_handle(environment)
    await environment.runtime.stop(handle, 'injected_worker_interruption')
    assert (await terminal(client, interrupted))['status'] == 'failed'
    assert not environment.runtime.is_identity_alive(handle.identity)
    monkeypatch.setattr(environment.runtime, '_command', ExportProcessRuntime._command.__get__(environment.runtime))
    response = await client.post('/api/v1/exports/tasks', json=body(format=format), headers=headers())
    assert response.status_code == 202
    id = response.json()['data']['id']
    assert (await completed(client, id))['can_download']
    result = await client.get(f'/api/v1/exports/tasks/{id}/download', headers=headers())
    assert result.status_code == 200
    assert int(result.headers['content-length']) == len(result.content)
    if format == 'json':
        assert [row['id'] for row in result.json()] == [1, 2]
    elif format == 'csv':
        rows = list(csv.reader(io.StringIO(result.content.decode('utf-8-sig'))))
        assert [row[0] for row in rows[1:]] == ['1', '2']
    elif format == 'xlsx':
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(result.content))
        assert [workbook.active.cell(row, 1).value for row in (2, 3)] == [1, 2]
        workbook.close()
    elif format == 'docx':
        from docx import Document
        assert '测试题 1' in '\n'.join(p.text for p in Document(io.BytesIO(result.content)).paragraphs)
    elif format == 'pdf':
        import fitz
        with fitz.open(stream=result.content, filetype='pdf') as document:
            assert document.page_count >= 2
    else:
        from pptx import Presentation
        assert len(Presentation(io.BytesIO(result.content)).slides) >= 2
    assert not environment.runtime._runs
    assert not environment.files._readers
    assert not (environment.files.root / '.worker.json').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['publish', 'commit'])
async def test_result_publication_failure_never_returns_download(task_client, monkeypatch, failure):
    client, environment = task_client, task_client.environment
    if failure == 'publish':
        original = environment.files.publish
        def fail(*args):
            raise OSError('injected publication failure')
        monkeypatch.setattr(environment.files, 'publish', fail)
    else:
        original = environment.repository.finish
        async def fail(claim, status, result, error_code, now):
            if status == 'succeeded':
                from sqlalchemy.exc import OperationalError
                raise OperationalError('injected commit failure', None, RuntimeError('fault'))
            return await original(claim, status, result, error_code, now)
        monkeypatch.setattr(environment.repository, 'finish', fail)
    response = await client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    id = response.json()['data']['id']
    failed = await terminal(client, id)
    assert failed['status'] == 'failed'
    assert failed['can_download'] is False
    download = await client.get(f'/api/v1/exports/tasks/{id}/download', headers=headers())
    assert download.status_code == 409
    assert not environment.runtime.has_unconfirmed_processes
    if failure == 'publish':
        monkeypatch.setattr(environment.files, 'publish', original)
    else:
        monkeypatch.setattr(environment.repository, 'finish', original)
    response = await client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    assert (await completed(client, response.json()['data']['id']))['status'] == 'succeeded'
