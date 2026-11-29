"""Guard and exit assertions use actual child processes and OS identities."""
import asyncio
from datetime import datetime, timezone
import json
import os
import sys
from uuid import uuid4
import pytest
from app.config import settings
from app.services.export_tasks.contracts import ExportTaskClaim, ExportTaskLimits, WorkerSpec
from app.services.export_tasks.files import ExportTaskFiles


def worker_spec(tmp_path, mode='hang', memory_mb=1024):
    limits = ExportTaskLimits.from_settings(settings).model_copy(update={'memory_bytes': memory_mb * 1024**2})
    files = ExportTaskFiles(tmp_path / 'private', limits)
    generation = files.initialize()
    claim = ExportTaskClaim(task_id=uuid4().hex, claim_token=uuid4().hex,
        user_id=1, username='test', question_ids=(1,), format='json', watermark=True,
        runtime_generation=generation, started_at=datetime.now(timezone.utc).replace(tzinfo=None))
    directory = files.prepare(claim)
    upload = tmp_path / 'uploads'
    upload.mkdir()
    return WorkerSpec(claim=claim, work_dir=directory, upload_root=upload,
        database_config={'probe_mode': mode}, limits=limits)


def probe_runtime(spec):
    from app.services.export_tasks.runtime import ExportProcessRuntime
    class ProbeRuntime(ExportProcessRuntime):
        def _command(self, *args):
            return super()._command(*args) + ['--probe']
    return ProbeRuntime(spec.work_dir.parent, spec.limits)


async def wait_for_file(path, seconds=8):
    async with asyncio.timeout(seconds):
        while not path.exists() or path.stat().st_size == 0:
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_stop_waits_for_real_exit(tmp_path):
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    handle = None
    try:
        handle = await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        await wait_for_file(spec.work_dir / 'heartbeat')
        assert runtime.is_identity_alive(handle.identity)
        outcome = await runtime.stop(handle, reason='cancel')
        assert outcome.exit_code != 0
        assert handle.process.returncode is not None
        assert not runtime.is_identity_alive(handle.identity)
        size = (spec.work_dir / 'heartbeat').stat().st_size
        await asyncio.sleep(0.15)
        assert (spec.work_dir / 'heartbeat').stat().st_size == size
    finally:
        if handle is not None and handle.process.returncode is None:
            await runtime.stop(handle, reason='test_cleanup')
        runtime.close()


@pytest.mark.asyncio
async def test_normal_exit_outcome_survives_delayed_wait(tmp_path):
    spec = worker_spec(tmp_path, mode='exit')
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    try:
        handle = await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        await asyncio.sleep(0.5)
        assert (await runtime.wait(handle)).exit_code == 0
        assert handle.process.returncode == 0
        assert not (spec.work_dir.parent / '.worker.json').exists()
        assert not (spec.work_dir / '.worker-spec.json').exists()
    finally:
        runtime.close()


@pytest.mark.asyncio
async def test_job_assignment_failure_reaps_child_and_removes_spec(tmp_path, monkeypatch):
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    observed = []
    def reject(handle):
        observed.append(handle)
        raise OSError('synthetic guard assignment failure')
    monkeypatch.setattr(runtime, '_attach_guard', reject)
    try:
        with pytest.raises(OSError):
            await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        assert len(observed) == 1
        assert observed[0].process.returncode is not None
        assert not runtime.is_identity_alive(observed[0].identity)
        assert not (spec.work_dir / '.worker-spec.json').exists()
    finally:
        runtime.close()


@pytest.mark.asyncio
async def test_memory_allocation_fails_with_real_platform_limit(tmp_path):
    # 限额必须高于解释器与 pydantic 的地址空间基线：Linux 的 RLIMIT_AS 若在导入阶段
    # 就耗尽，bootstrap 会把 MemoryError 吞成 127，测不到"分配失败退出 12"这条契约。
    spec = worker_spec(tmp_path, mode='memory', memory_mb=512)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    handle = None
    try:
        handle = await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        async with asyncio.timeout(10):
            outcome = await runtime.wait(handle)
        assert outcome.exit_code == 12
        assert outcome.error_code == 'memory_budget'
        assert not runtime.is_identity_alive(handle.identity)
    finally:
        if handle is not None and handle.process.returncode is None:
            await runtime.stop(handle, 'test_cleanup')
        runtime.close()


@pytest.mark.asyncio
async def test_oversized_message_is_bounded_and_worker_is_reaped(tmp_path):
    spec = worker_spec(tmp_path, mode='oversized_message')
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    handle = None
    try:
        handle = await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        async with asyncio.timeout(10):
            outcome = await runtime.wait(handle)
        assert outcome.error_code == 'worker_protocol'
        assert not runtime.is_identity_alive(handle.identity)
    finally:
        if handle is not None and handle.process.returncode is None:
            await runtime.stop(handle, 'test_cleanup')
        runtime.close()


@pytest.mark.asyncio
async def test_invalid_registration_fails_closed(tmp_path):
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    try:
        (spec.work_dir.parent / '.worker.json').write_bytes(b'not-json')
        with pytest.raises(RuntimeError):
            await runtime.recover_previous()
        assert (spec.work_dir.parent / '.worker.json').exists()
    finally:
        runtime.close()


@pytest.mark.asyncio
async def test_job_handle_is_not_inherited(tmp_path):
    if sys.platform != 'win32':
        pytest.skip('Windows Job handle verification')
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    handle = None
    try:
        handle = await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        assert handle.guard.inheritable is False
    finally:
        if handle is not None:
            await runtime.stop(handle, 'test_cleanup')
        runtime.close()


def test_unknown_platform_is_rejected(tmp_path, monkeypatch):
    from app.services.export_tasks import runtime as module
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    with monkeypatch.context() as scoped:
        scoped.setattr(module.sys, 'platform', 'unsupported')
        with pytest.raises(RuntimeError):
            runtime.acquire_instance_lock()
    runtime.close()


def test_linux_missing_pidfd_is_rejected(tmp_path, monkeypatch):
    if not sys.platform.startswith('linux'):
        pytest.skip('Linux pidfd support gate')
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    with monkeypatch.context() as scoped:
        scoped.delattr(os, 'pidfd_open')
        with pytest.raises(RuntimeError):
            runtime.acquire_instance_lock()
    runtime.close()


@pytest.mark.asyncio
async def test_concurrent_start_has_only_one_worker(tmp_path):
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    handles = []
    try:
        results = await asyncio.gather(*(runtime.start(spec, asyncio.get_running_loop().time() + 10)
                                         for _ in range(2)), return_exceptions=True)
        handles = [value for value in results if not isinstance(value, BaseException)]
        assert len(handles) == 1
        assert sum(isinstance(value, RuntimeError) for value in results) == 1
    finally:
        for handle in handles:
            await runtime.stop(handle, 'test_cleanup')
        runtime.close()


@pytest.mark.asyncio
async def test_unconfirmed_pre_guard_exit_keeps_instance_lock(tmp_path, monkeypatch):
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    observed = []
    original_terminate = runtime._terminate_confirmed
    def reject(handle):
        observed.append(handle)
        raise OSError('synthetic guard failure')
    async def cannot_confirm(process):
        raise ExportRuntimeSafetyError('synthetic OS confirmation failure')
    monkeypatch.setattr(runtime, '_attach_guard', reject)
    monkeypatch.setattr(runtime, '_terminate_confirmed', cannot_confirm)
    try:
        with pytest.raises(ExportRuntimeSafetyError):
            await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        assert observed[0].process.returncode is None
        with pytest.raises(ExportRuntimeSafetyError):
            runtime.close()
    finally:
        if observed:
            await original_terminate(observed[0].process)
        runtime.close()


@pytest.mark.asyncio
async def test_no_go_handshake_exits_before_loading_worker(tmp_path):
    from app.services.export_tasks.runtime import ExportRuntimeSafetyError
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    observed = []
    async def delay_go(handle):
        observed.append(handle)
        await asyncio.sleep(6)
    runtime._before_go = delay_go
    try:
        with pytest.raises(ExportRuntimeSafetyError):
            await runtime.start(spec, asyncio.get_running_loop().time() + 10)
        assert observed[0].process.returncode is not None
        assert not runtime.is_identity_alive(observed[0].identity)
        assert not (spec.work_dir / 'heartbeat').exists()
    finally:
        for run in list(runtime._runs.values()):
            await runtime.stop(run.handle, 'test_cleanup')
        runtime.close()


def test_second_instance_lock_acquisition_failed(tmp_path):
    spec = worker_spec(tmp_path)
    first = probe_runtime(spec)
    second = probe_runtime(spec)
    first.acquire_instance_lock()
    try:
        with pytest.raises(RuntimeError):
            second.acquire_instance_lock()
    finally:
        second.close()
        first.close()
    second.acquire_instance_lock()
    second.close()


@pytest.mark.asyncio
async def test_pid_reuse_never_kills_other_process(tmp_path):
    from app.services.export_tasks.runtime import process_identity
    from app.services.export_tasks.contracts import WorkerIdentity
    spec = worker_spec(tmp_path)
    runtime = probe_runtime(spec)
    runtime.acquire_instance_lock()
    executable = sys._base_executable if sys.platform == 'win32' else sys.executable
    unrelated = await asyncio.create_subprocess_exec(executable, '-c', 'import time; time.sleep(30)',
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        # 取另一个真实进程的合法身份：Linux 要求 "<boot_uuid>:<ticks>"，伪造字符串
        # 会在 validate_identity 提前抛错，测不到"身份不符就不发终止信号"。
        identity = WorkerIdentity(pid=unrelated.pid, created_identity=process_identity(os.getpid()),
                                  runtime_token=uuid4().hex)
        (spec.work_dir.parent / '.worker.json').write_text(identity.model_dump_json(), encoding='utf-8')
        await runtime.recover_previous()
        assert unrelated.returncode is None
        assert process_identity(unrelated.pid) != identity.created_identity
    finally:
        unrelated.kill()
        await unrelated.wait()
        runtime.close()
