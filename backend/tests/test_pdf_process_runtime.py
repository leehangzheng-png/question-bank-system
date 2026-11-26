"""Real worker processes prove hard limits and exit-before-cleanup ordering."""
import asyncio
import time

import pytest

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.pdf_process.contracts import PdfLimits
from app.services.pdf_process.runtime import PdfProcessRuntime


class ProbeRuntime(PdfProcessRuntime):
    def _command(self):
        return super()._command() + ['--probe']


def runtime_and_source(tmp_path, mode='hang', *, timeout=5., memory_mb=128):
    source = tmp_path / 'source.pdf'
    source.write_text('%PDF-\n' + mode, encoding='ascii')
    limits = PdfLimits.from_settings(settings).model_copy(update={
        'timeout_seconds': timeout, 'memory_bytes': memory_mb * 1024**2,
    })
    return ProbeRuntime(limits, temp_root=tmp_path), source


async def wait_for_worker(runtime):
    async with asyncio.timeout(8):
        while runtime.work_dir is None or not (runtime.work_dir / 'heartbeat').exists():
            await asyncio.sleep(.02)


@pytest.mark.asyncio
async def test_memory_budget_is_enforced_by_the_platform(tmp_path):
    runtime, source = runtime_and_source(tmp_path, 'memory')
    with pytest.raises(PayloadTooLargeError, match='memory'):
        await runtime.extract(source)
    assert runtime.process.returncode is not None
    assert not runtime.needs_recovery
    assert list(tmp_path.glob('qbank-pdf-*')) == []


@pytest.mark.asyncio
async def test_hung_native_worker_is_terminated_at_timeout(tmp_path):
    runtime, source = runtime_and_source(tmp_path, timeout=1.5)
    with pytest.raises(BadRequestError, match='超时'):
        await runtime.extract(source)
    assert runtime.process.returncode is not None
    assert not runtime.needs_recovery


@pytest.mark.asyncio
async def test_timeout_also_covers_before_go_handshake(tmp_path):
    runtime, source = runtime_and_source(tmp_path, timeout=.5)

    async def hold():
        await asyncio.Event().wait()

    runtime._before_go = hold
    with pytest.raises(BadRequestError, match='超时'):
        await asyncio.wait_for(runtime.extract(source), 3)
    assert runtime.process.returncode is not None
    assert not runtime.needs_recovery


@pytest.mark.asyncio
async def test_repeated_cancellation_confirms_real_exit_before_cleanup(tmp_path, monkeypatch):
    runtime, source = runtime_and_source(tmp_path)
    task = asyncio.create_task(runtime.extract(source))
    await wait_for_worker(runtime)
    directory = runtime.work_dir
    original = runtime.anchor.terminate_and_wait

    def delayed_stop(seconds):
        time.sleep(.2)
        assert directory.exists()
        original(seconds)

    monkeypatch.setattr(runtime.anchor, 'terminate_and_wait', delayed_stop)
    task.cancel()
    await asyncio.sleep(.03)
    task.cancel()
    await asyncio.sleep(.03)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.process.returncode is not None
    assert not directory.exists()
    assert runtime.anchor is None and runtime.guard is None


@pytest.mark.asyncio
async def test_guard_failure_kills_worker_before_native_code(tmp_path):
    runtime, source = runtime_and_source(tmp_path)

    def reject():
        raise OSError('synthetic guard failure')

    runtime._attach_guard = reject
    from app.services.pdf_process.runtime import PdfRuntimeSafetyError
    with pytest.raises(PdfRuntimeSafetyError):
        await runtime.extract(source)
    assert runtime.process.returncode is not None
    assert not runtime.needs_recovery


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,error', [
    ('bad_manifest', BadRequestError), ('oversized_manifest', PayloadTooLargeError),
    ('missing_image', BadRequestError),
    ('invalid_metadata', BadRequestError),
])
async def test_broken_or_oversize_result_never_leaves_private_files(tmp_path, mode, error):
    runtime, source = runtime_and_source(tmp_path, mode)
    with pytest.raises(error):
        await runtime.extract(source)
    assert not runtime.needs_recovery


@pytest.mark.asyncio
async def test_shutdown_settles_source_copy_before_deleting_work_dir(tmp_path, monkeypatch):
    import threading
    runtime, source = runtime_and_source(tmp_path, 'exit')
    started, release = threading.Event(), threading.Event()
    original = runtime._prepare

    def prepare(path):
        original(path)
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(runtime, '_prepare', prepare)
    parsing = asyncio.create_task(runtime.extract(source))
    await asyncio.to_thread(started.wait, 5)
    directory = runtime.work_dir
    shutdown = asyncio.create_task(runtime.finish())
    try:
        await asyncio.sleep(.05)
        assert not shutdown.done(), 'shutdown deleted source while copying was still active'
        assert directory.exists()
    finally:
        release.set()
        await asyncio.gather(parsing, shutdown, return_exceptions=True)
    assert runtime.process is None
    assert not directory.exists()


@pytest.mark.asyncio
async def test_shutdown_settles_result_read_before_deleting_work_dir(tmp_path, monkeypatch):
    import threading
    runtime, source = runtime_and_source(tmp_path, 'exit')
    entered, release = threading.Event(), threading.Event()
    original = runtime._read_result

    def read():
        entered.set()
        assert release.wait(5)
        return original()

    monkeypatch.setattr(runtime, '_read_result', read)
    parsing = asyncio.create_task(runtime.extract(source))
    assert await asyncio.to_thread(entered.wait, 8)
    directory = runtime.work_dir
    shutdown = asyncio.create_task(runtime.finish())
    try:
        await asyncio.sleep(.05)
        assert not shutdown.done(), 'shutdown deleted results while reading was active'
        assert directory.exists()
    finally:
        release.set()
        outcomes = await asyncio.gather(parsing, shutdown, return_exceptions=True)
    assert not any(isinstance(value, BaseException) for value in outcomes)
    assert not directory.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,error', [
    ('image_exact', None), ('image_over', PayloadTooLargeError),
    ('total_over', PayloadTooLargeError), ('hardlink_image', BadRequestError),
])
async def test_output_byte_budgets_and_link_rejection(tmp_path, mode, error):
    runtime, source = runtime_and_source(tmp_path, mode)
    runtime.limits.budget_settings.update(MAX_UPLOAD_SIZE_MB=1, SMART_DOC_SESSION_MAX_MB=1)
    if error:
        with pytest.raises(error):
            await runtime.extract(source)
    else:
        extracted = await runtime.extract(source)
        assert len(extracted[1][0]) == 1024**2
    assert not runtime.needs_recovery


@pytest.mark.asyncio
async def test_source_byte_budget_rejects_before_spawning(tmp_path):
    runtime, source = runtime_and_source(tmp_path, 'exit')
    runtime.limits.budget_settings['SMART_DOC_MAX_UPLOAD_MB'] = 1
    source.write_bytes(b'x' * (1024**2 + 1))
    with pytest.raises(PayloadTooLargeError, match='上传预算'):
        await runtime.extract(source)
    assert runtime.process is None and not runtime.needs_recovery


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['identity_write', 'result_read'])
async def test_shutdown_prevents_new_io_after_ready(tmp_path, monkeypatch, stage):
    runtime, source = runtime_and_source(tmp_path, 'exit')
    entered, release = asyncio.Event(), asyncio.Event()
    original = runtime._write_owner

    async def write(**values):
        if values.get('child') is not None:
            entered.set()
            await release.wait()
        return await original(**values)

    if stage == 'identity_write':
        monkeypatch.setattr(runtime, '_write_owner', write)
    else:
        start = runtime._start

        async def held_start(deadline):
            await start(deadline)
            wait = runtime.process.wait

            async def held_wait():
                result = await wait()
                if asyncio.current_task() is parsing:
                    entered.set()
                    await release.wait()
                return result

            runtime.process.wait = held_wait

        monkeypatch.setattr(runtime, '_start', held_start)
    parsing = asyncio.create_task(runtime.extract(source))
    try:
        await asyncio.wait_for(entered.wait(), 8)
        await runtime.finish()
        release.set()
        with pytest.raises(BadRequestError, match='关闭'):
            await parsing
    finally:
        release.set()
        await asyncio.gather(parsing, return_exceptions=True)
    assert not runtime.needs_recovery
