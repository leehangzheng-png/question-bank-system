"""Expired PDF phases must settle safely without publishing late results."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from app.config import settings
from app.exceptions import BadRequestError
from app.services.pdf_process import service
from app.services.pdf_process.contracts import PdfLimits
from app.services.pdf_process.runtime import PdfProcessRuntime
from app.services.smart_doc_parser import ExtractedDocument


@pytest.mark.parametrize('layer', ['service', 'runtime'])
async def test_zero_deadline_is_expired_before_any_work(tmp_path, monkeypatch, layer):
    def forbidden(*args, **kwargs):
        raise AssertionError('expired request started work')
    if layer == 'service':
        monkeypatch.setattr(service, 'PdfProcessRuntime', forbidden)
        call = service.parse_pdf_document(tmp_path / 'missing.pdf', 'expired.pdf', deadline=0)
    else:
        runtime = PdfProcessRuntime(PdfLimits.from_settings(settings), temp_root=tmp_path)
        monkeypatch.setattr(runtime, '_prepare', forbidden)
        call = runtime.extract(tmp_path / 'missing.pdf', deadline=0)
    with pytest.raises(BadRequestError, match='预算|超时'):
        await call


@pytest.mark.parametrize('phase', ['prepare', 'read'])
async def test_runtime_phase_overrun_rejects_after_thread_settles(tmp_path, phase):
    entered, release = threading.Event(), threading.Event()
    starts = []
    class Runtime(PdfProcessRuntime):
        def gate(self):
            entered.set()
            assert release.wait(3)
        def _prepare(self, source):
            if phase == 'prepare':
                self.gate()
        async def _start(self, deadline):
            starts.append(True)
            async def wait():
                return 0
            self.process = SimpleNamespace(returncode=0, wait=wait)
        def _read_result(self):
            if phase == 'read':
                self.gate()
            return ExtractedDocument('正文', [], {})
    runtime = Runtime(PdfLimits.from_settings(settings), temp_root=tmp_path)
    deadline = asyncio.get_running_loop().time() + .3
    task = asyncio.create_task(runtime.extract(tmp_path / 'unused.pdf', deadline=deadline))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        await asyncio.sleep(max(0, deadline - asyncio.get_running_loop().time()) + .02)
        assert not task.done(), 'thread ownership was released before IO settled'
        release.set()
        with pytest.raises(BadRequestError, match='超时'):
            await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert not runtime.needs_recovery
    if phase == 'prepare':
        assert starts == [], 'expired preparation started a native worker'


@pytest.mark.parametrize('slow_stage', [False, True])
async def test_service_stage_budget_and_owned_cleanup(tmp_path, monkeypatch, slow_stage):
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    class Runtime:
        needs_recovery = False
        def __init__(self, limits):
            pass
        async def extract(self, path, *, deadline):
            return ExtractedDocument('正文', [], {})
    monkeypatch.setattr(service, 'PdfProcessRuntime', Runtime)
    entered, release = threading.Event(), threading.Event()
    owned = []
    foreign = tmp_path / 'uploads/smart_doc' / ('c' * 32)
    foreign.mkdir(parents=True)
    (foreign / 'keep').write_text('foreign')
    original = service.smart_doc_parser.stage_extracted
    def stage(extracted, filename):
        result = original(extracted, filename)
        directory = foreign.parent / result['session_id']
        directory.mkdir(exist_ok=True)
        (directory / 'owned').write_text('temporary')
        owned.append(directory)
        if slow_stage:
            entered.set()
            assert release.wait(3)
        return result
    monkeypatch.setattr(service.smart_doc_parser, 'stage_extracted', stage)
    deadline = asyncio.get_running_loop().time() + (.3 if slow_stage else 5)
    task = asyncio.create_task(service.parse_pdf_document(tmp_path / 'unused.pdf', 'budget.pdf', deadline=deadline))
    try:
        if slow_stage:
            assert await asyncio.to_thread(entered.wait, 2)
            await asyncio.sleep(max(0, deadline - asyncio.get_running_loop().time()) + .02)
            assert not task.done()
            release.set()
            with pytest.raises(BadRequestError, match='预算|超时'):
                await task
            assert not owned[0].exists()
        else:
            result = await task
            assert result['text'] == '正文'
            assert owned[0].exists()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        for folder in owned:
            if folder.exists():
                service.discard_unpublished_session(folder.name)
    assert (foreign / 'keep').read_text() == 'foreign'
    assert not service.admission().lock.locked()
