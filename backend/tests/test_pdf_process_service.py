"""Admission, recovery and staging ownership with actual protected workers."""
import asyncio
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from app.config import settings
from app.exceptions import BadRequestError
from app.services.document_image_budget import discard_unpublished_session
from app.services.pdf_process import service
from app.services.pdf_process.runtime import PdfRuntimeSafetyError
from tests.test_pdf_process_runtime import ProbeRuntime, wait_for_worker


@pytest.fixture
def probe_service(tmp_path, monkeypatch):
    observed = []
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))

    def factory(limits):
        runtime = ProbeRuntime(limits, temp_root=tmp_path)
        observed.append(runtime)
        return runtime

    monkeypatch.setattr(service, 'PdfProcessRuntime', factory)

    def source(mode):
        path = tmp_path / f'{mode}.pdf'
        path.write_text('%PDF-\n' + mode, encoding='ascii')
        return path

    return observed, source


async def wait_for_started(observed):
    async with asyncio.timeout(8):
        while not observed:
            await asyncio.sleep(.02)
    await wait_for_worker(observed[0])


@pytest.mark.asyncio
async def test_busy_pdf_slot_does_not_start_another_worker_or_block_health(probe_service, client):
    observed, source = probe_service
    first = asyncio.create_task(service.parse_pdf_document(source('hang'), 'hang.pdf'))
    try:
        await wait_for_started(observed)
        started = time.monotonic()
        health = await client.get('/api/health')
        assert health.status_code == 200 and health.json()['data']['database'] == 'ok'
        assert time.monotonic() - started < 1
        with pytest.raises(BadRequestError, match='其他文档'):
            await service.parse_pdf_document(source('exit'), 'second.pdf')
        assert len(observed) == 1
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
    assert not service.admission().lock.locked()
    assert not observed[0].needs_recovery


@pytest.mark.asyncio
async def test_unconfirmed_exit_retains_slot_and_private_files_until_recovery(probe_service, monkeypatch):
    observed, source = probe_service
    first = asyncio.create_task(service.parse_pdf_document(source('hang'), 'hang.pdf'))
    await wait_for_started(observed)
    runtime = observed[0]
    directory = runtime.work_dir
    anchor = runtime.anchor
    original = anchor.terminate_and_wait

    def reject(seconds):
        raise RuntimeError('synthetic unconfirmed exit')

    monkeypatch.setattr(anchor, 'terminate_and_wait', reject)
    try:
        first.cancel()
        with pytest.raises(PdfRuntimeSafetyError):
            await first
        state = service.admission()
        assert state.lock.locked() and runtime in state.pending
        assert directory.exists() and runtime.process.returncode is None
        with pytest.raises(PdfRuntimeSafetyError):
            await service.parse_pdf_document(source('exit'), 'blocked.pdf')
        assert len(observed) == 1
    finally:
        monkeypatch.setattr(anchor, 'terminate_and_wait', original)
        await service.recover_pending(service.admission())
        await asyncio.gather(first, return_exceptions=True)
    assert not directory.exists() and not service.admission().lock.locked()
    result = await service.parse_pdf_document(source('exit'), 'recovered.pdf')
    discard_unpublished_session(result['session_id'])
    assert len(observed) == 2


@pytest.mark.asyncio
async def test_cancellation_waits_for_staging_then_discards_only_owned_session(
    probe_service, tmp_path, monkeypatch,
):
    observed, source = probe_service
    entered, release = threading.Event(), threading.Event()
    directories = []
    foreign = Path(settings.UPLOAD_DIR) / 'smart_doc' / ('a' * 32)
    foreign.mkdir(parents=True)
    (foreign / 'keep').write_text('foreign', encoding='ascii')
    original = service.smart_doc_parser.stage_extracted

    def stage(extracted, filename):
        result = original(extracted, filename)
        directory = Path(settings.UPLOAD_DIR) / 'smart_doc' / result['session_id']
        (directory / 'owned').write_text('owned', encoding='ascii')
        directories.append(directory)
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(service.smart_doc_parser, 'stage_extracted', stage)
    task = asyncio.create_task(service.parse_pdf_document(source('exit'), 'stage.pdf'))
    try:
        assert await asyncio.to_thread(entered.wait, 8)
        task.cancel()
        await asyncio.sleep(.03)
        task.cancel()
        assert not task.done() and directories[0].exists()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert not directories[0].exists()
    assert (foreign / 'keep').read_text(encoding='ascii') == 'foreign'
    assert not service.admission().lock.locked()


@pytest.mark.asyncio
async def test_failed_stage_does_not_delete_colliding_existing_session(probe_service, monkeypatch):
    observed, source = probe_service
    from app.services import smart_doc_parser as parser_module
    session_id = 'b' * 32
    foreign = Path(settings.UPLOAD_DIR) / 'smart_doc' / session_id
    foreign.mkdir(parents=True)
    (foreign / 'keep').write_text('foreign', encoding='ascii')
    monkeypatch.setattr(parser_module.uuid, 'uuid4', lambda: SimpleNamespace(hex=session_id))
    with pytest.raises(BadRequestError, match='已经存在'):
        await service.parse_pdf_document(source('exit'), 'collision.pdf')
    assert (foreign / 'keep').read_text(encoding='ascii') == 'foreign'
    assert not service.admission().lock.locked()


@pytest.mark.asyncio
async def test_shutdown_kills_active_worker_and_next_start_reopens_admission(probe_service):
    observed, source = probe_service
    task = asyncio.create_task(service.parse_pdf_document(source('hang'), 'shutdown.pdf'))
    await wait_for_started(observed)
    await service.shutdown_pdf_workers()
    await asyncio.gather(task, return_exceptions=True)
    assert observed[0].process.returncode is not None
    assert not observed[0].needs_recovery
    with pytest.raises(BadRequestError, match='关闭'):
        await service.parse_pdf_document(source('exit'), 'closed.pdf')
    await service.startup_pdf_workers()
    result = await service.parse_pdf_document(source('exit'), 'restarted.pdf')
    discard_unpublished_session(result['session_id'])
    assert len(observed) == 2


@pytest.mark.asyncio
async def test_admission_deadline_bounds_wait_for_pending_recovery(probe_service, monkeypatch):
    observed, source = probe_service
    entered, release = asyncio.Event(), asyncio.Event()

    async def recovery(state):
        entered.set()
        await release.wait()

    monkeypatch.setattr(service, 'recover_pending', recovery)
    service.admission().pending.add(object())
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(service.parse_pdf_document(
        source('exit'), 'busy.pdf', deadline=loop.time() + .1))
    try:
        await entered.wait()
        with pytest.raises(BadRequestError, match='其他文档'):
            await asyncio.wait_for(asyncio.shield(task), .5)
        assert not observed
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        service.admission().pending.clear()


@pytest.mark.asyncio
async def test_shutdown_waits_for_staging_and_discards_unpublished_session(probe_service, monkeypatch):
    _, source = probe_service
    entered, release = threading.Event(), threading.Event()
    directories = []
    original = service.smart_doc_parser.stage_extracted

    def stage(extracted, filename):
        result = original(extracted, filename)
        directories.append(Path(settings.UPLOAD_DIR) / 'smart_doc' / result['session_id'])
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(service.smart_doc_parser, 'stage_extracted', stage)
    parsing = asyncio.create_task(service.parse_pdf_document(source('exit'), 'shutdown-stage.pdf'))
    shutdown = None
    try:
        assert await asyncio.to_thread(entered.wait, 8)
        shutdown = asyncio.create_task(service.shutdown_pdf_workers())
        await asyncio.sleep(.05)
        assert not shutdown.done(), 'shutdown left a staged request running'
    finally:
        release.set()
        await asyncio.gather(parsing, *([shutdown] if shutdown else []), return_exceptions=True)
        # Counterfactual cleanup keeps this test isolated even on failure.
        if directories and directories[0].exists():
            existed_after_shutdown = True
            discard_unpublished_session(directories[0].name)
        else:
            existed_after_shutdown = False
    assert parsing.cancelled()
    assert not existed_after_shutdown
