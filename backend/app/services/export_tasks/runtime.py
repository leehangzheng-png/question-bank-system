"""Single-instance, guarded subprocesses. Task state remains the scheduler's job."""
import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
from uuid import uuid4
from loguru import logger
from app.services.export_tasks.contracts import ExportProgress, WorkerHandle, WorkerIdentity, WorkerOutcome
from app.services.export_tasks.files import check_path

class ExportRuntimeSafetyError(RuntimeError):
    """The caller must retain its execution/maintenance slot on this failure."""

def platform_api():
    if sys.platform == 'win32':
        from . import runtime_windows
        return runtime_windows
    if sys.platform.startswith('linux'):
        from . import runtime_linux
        runtime_linux.check_support()
        return runtime_linux
    raise ExportRuntimeSafetyError('当前平台不支持受控导出进程')

def process_identity(pid):
    return platform_api().process_identity(pid)

def atomic_write(path, data):
    check_path(path.parent)
    temporary = path.with_name(f'.{path.name}.{uuid4().hex}.part')
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        check_path(path, must_exist=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

@dataclass
class Run:
    handle: WorkerHandle
    spec_file: Path
    total_count: int
    reader: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

class ExportProcessRuntime:
    def __init__(self, root, limits):
        self.root = Path(os.path.abspath(root))
        self.limits = limits
        self._instance = None
        self._runs = {}
        self._starting = False
        self._pending_processes = []

    @property
    def has_unconfirmed_processes(self):
        return self._starting or any(process.returncode is None for process in self._pending_processes) or any(
            run.handle.process.returncode is None for run in self._runs.values())

    async def confirm_exit_all(self):
        """Retained startup processes are owned even before a handle is returned."""
        for process in tuple(self._pending_processes):
            await self._terminate_confirmed(process)
            self._pending_processes.remove(process)
        for run in tuple(self._runs.values()):
            await self.stop(run.handle, 'runtime_recovery')

    def acquire_instance_lock(self):
        platform_api()  # Never fall back to an unprotected platform.
        if self._instance is not None:
            raise ExportRuntimeSafetyError('导出运行器已持有实例锁')
        check_path(self.root)
        path = check_path(self.root / '.instance.lock', must_exist=False)
        stream = path.open('a+b')
        try:
            if path.stat().st_size == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            if sys.platform == 'win32':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException as error:
            stream.close()
            raise ExportRuntimeSafetyError('另一导出运行器已持有实例锁') from error
        self._instance = stream

    def _open_identity(self, identity):
        api = platform_api()
        process = (api.WindowsProcess.open(identity.pid) if sys.platform == 'win32'
                   else api.LinuxProcess.open(identity.pid, expected_identity=identity.created_identity))
        if process is None:
            return None
        try:
            if process.identity != identity.created_identity or not process.alive():
                process.close()
                return None
            return process
        except BaseException:
            process.close()
            raise

    def is_identity_alive(self, identity):
        process = self._open_identity(identity)
        if process is None:
            return False
        process.close()
        return True

    async def recover_previous(self):
        if self._instance is None:
            raise ExportRuntimeSafetyError('恢复前必须持有实例锁')
        marker = self.root / '.worker.json'
        if not marker.exists():
            return
        check_path(marker)
        if marker.stat().st_size > 2048:
            raise ExportRuntimeSafetyError('导出进程登记无效')
        try:
            identity = WorkerIdentity.model_validate_json(marker.read_bytes())
        except ValueError as error:
            raise ExportRuntimeSafetyError('导出进程登记无效，拒绝恢复调度') from error
        process = self._open_identity(identity)
        if process is not None:
            try:
                await asyncio.to_thread(process.terminate_and_wait)
            except BaseException as error:
                raise ExportRuntimeSafetyError('上一导出进程退出未确认') from error
            finally:
                process.close()
        else:
            logger.warning('上一导出进程已退出或创建身份已变化，未按 PID 发出终止信号')
        marker.unlink()

    def _command(self, spec_file, parent_identity, token, memory_bytes):
        # Windows venv redirectors spawn another PID. Use the real interpreter.
        executable = sys._base_executable if sys.platform == 'win32' else sys.executable
        return [executable, '-m', 'app.services.export_tasks.bootstrap', str(spec_file),
                str(os.getpid()), parent_identity, token, str(memory_bytes)]

    async def _before_go(self, handle):
        """Internal handshake seam; no command/path choice is exposed through HTTP."""

    async def _before_guard(self, handle):
        """Internal crash-injection seam. The child has not received GO."""

    def _attach_guard(self, handle):
        process = self._open_identity(handle.identity)
        if process is None:
            raise ExportRuntimeSafetyError('导出进程在建立保护前已退出')
        if sys.platform == 'win32':
            from .runtime_windows import WindowsJob
            try:
                guard = WindowsJob(self.limits.memory_bytes)
                try:
                    guard.attach(process)
                except BaseException:
                    guard.close()
                    raise
                handle.guard = guard
            finally:
                process.close()
        else:
            handle.guard = process  # pidfd keeps subsequent identity checks anchored.

    async def _terminate_confirmed(self, process):
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        try:
            async with asyncio.timeout(2):
                await process.wait()
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                async with asyncio.timeout(3):
                    await process.wait()
            except TimeoutError as error:
                raise ExportRuntimeSafetyError('无法确认导出进程退出') from error
        if process.returncode is None:
            raise ExportRuntimeSafetyError('无法确认导出进程退出')

    async def start(self, spec, deadline):
        if self._starting or self._pending_processes:
            raise ExportRuntimeSafetyError('导出进程正在启动或退出尚未确认')
        self._starting = True
        try:
            return await self._start(spec, deadline)
        finally:
            self._starting = False

    async def _start(self, spec, deadline):
        if self._instance is None or self._runs:
            raise ExportRuntimeSafetyError('导出运行器未就绪或已有进程')
        loop = asyncio.get_running_loop()
        if deadline <= loop.time():
            raise TimeoutError('导出启动时间预算已耗尽')
        check_path(spec.work_dir)
        if spec.work_dir.parent != self.root:
            raise ExportRuntimeSafetyError('导出工作目录不属于运行器')
        token = uuid4().hex
        spec_file = spec.work_dir / '.worker-spec.json'
        encoded = spec.model_dump_json().encode('utf-8')
        if len(encoded) > self.limits.input_bytes:
            raise ExportRuntimeSafetyError('导出启动输入超出预算')
        await asyncio.to_thread(atomic_write, spec_file, encoded)
        parent_identity = process_identity(os.getpid())
        # Coverage's .pth startup hook can bind the system SQLite before the
        # project's loader. Keep this protected process startup deterministic.
        environment = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
        if sys.platform == 'win32':
            paths = [str(Path(sys.prefix) / 'Lib' / 'site-packages')]
            if environment.get('PYTHONPATH'):
                paths.append(environment['PYTHONPATH'])
            environment['PYTHONPATH'] = os.pathsep.join(paths)
        environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1',
                           OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
                           NUMEXPR_NUM_THREADS='1', TMP=str(spec.work_dir), TEMP=str(spec.work_dir),
                           TMPDIR=str(spec.work_dir), MPLCONFIGDIR=str(spec.work_dir / 'mpl-cache'))
        process = None
        handle = None
        try:
            # Linux's parent-death signal is tied to this creating event-loop thread.
            process = await asyncio.create_subprocess_exec(
                *self._command(spec_file, parent_identity, token, self.limits.memory_bytes),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=16384, env=environment,
                cwd=Path(__file__).resolve().parents[3], close_fds=True)
            self._pending_processes.append(process)
            async with asyncio.timeout(min(5, max(0.001, deadline - loop.time()))):
                ready_line = await process.stdout.readline()
            if len(ready_line) > 16384:
                raise ExportRuntimeSafetyError('导出握手超出预算')
            ready = json.loads(ready_line)
            if ready.pop('type', None) != 'ready':
                raise ExportRuntimeSafetyError('导出工作进程未建立保护')
            identity = WorkerIdentity.model_validate(ready)
            if identity.pid != process.pid or identity.runtime_token != token:
                raise ExportRuntimeSafetyError('导出握手身份不匹配')
            handle = WorkerHandle(identity=identity, process=process)
            async with asyncio.timeout(min(5, max(0.001, deadline - loop.time()))):
                await self._before_guard(handle)
            self._attach_guard(handle)
            run = Run(handle=handle, spec_file=spec_file, total_count=len(spec.claim.question_ids))
            self._runs[token] = run
            await asyncio.to_thread(atomic_write, self.root / '.worker.json', identity.model_dump_json().encode())
            async with asyncio.timeout(max(0.001, deadline - loop.time())):
                await self._before_go(handle)
            if loop.time() >= deadline:
                raise TimeoutError('导出启动超时')
            if process.returncode is not None:
                raise ExportRuntimeSafetyError('导出进程已在 GO 前退出')
            run.reader = asyncio.create_task(self._consume(run), name=f'export-output-{token[:8]}')
            handle.outcome_task = run.reader
            process.stdin.write(f'GO {token}\n'.encode('ascii'))
            await process.stdin.drain()
            process.stdin.close()
            self._pending_processes.remove(process)
            return handle
        except BaseException:
            if process is not None:
                await self._terminate_confirmed(process)
                self._pending_processes.remove(process)
            if handle is not None:
                run = self._runs.get(handle.identity.runtime_token)
                if run is not None and run.reader is not None:
                    # The reader owns retirement once started; two simultaneous
                    # Windows unlinks can fail with ERROR_ACCESS_DENIED.
                    await asyncio.shield(run.reader)
                else:
                    await self._retire(handle)
            await asyncio.to_thread(spec_file.unlink, missing_ok=True)
            raise

    async def _consume(self, run):
        reported = None
        protocol_failure = False
        try:
            while True:
                line = await run.handle.process.stdout.readline()
                if not line:
                    break
                if len(line) > 16384:
                    raise ValueError('oversized worker message')
                message = json.loads(line)
                if message.get('type') == 'progress':
                    progress = ExportProgress.model_validate(message['data'])
                    if progress.total_count != run.total_count:
                        raise ValueError('worker progress total changed')
                    previous = getattr(run.handle, 'progress', None)
                    order = {'reading': 0, 'rendering': 1, 'finalizing': 2}
                    if previous is not None and (progress.processed_count < previous.processed_count
                        or order[progress.phase] < order[previous.phase]):
                        raise ValueError('worker progress regressed')
                    run.handle.progress = progress
                elif message.get('type') == 'outcome' and reported is None:
                    reported = WorkerOutcome.model_validate(message['data'])
                elif message.get('type') == 'failure':
                    protocol_failure = True
                else:
                    raise ValueError('unexpected worker message')
        except (AttributeError, ValueError, KeyError, TypeError):
            protocol_failure = True
            await self._terminate_confirmed(run.handle.process)
        code = await run.handle.process.wait()
        if protocol_failure:
            outcome = WorkerOutcome(exit_code=code or 127, error_code='worker_protocol')
        elif reported is not None and reported.exit_code == code:
            outcome = reported
        else:
            outcome = WorkerOutcome(exit_code=code, error_code='worker_failed')
        await self._retire(run.handle)
        return outcome

    async def _retire(self, handle):
        run = self._runs.get(handle.identity.runtime_token)
        if handle.process.returncode is None:
            raise ExportRuntimeSafetyError('进程退出未确认，不能释放运行器')
        if handle.guard is not None:
            handle.guard.close()
            handle.guard = None
        if run is not None:
            marker = self.root / '.worker.json'
            for path in (run.spec_file, marker):
                try:
                    await asyncio.to_thread(path.unlink, missing_ok=True)
                except OSError as error:
                    # The anchored process is already gone. Startup checks any
                    # remaining registry identity before reuse; owned task cleanup
                    # retries spec deletion. File cleanup cannot undo real exit.
                    logger.warning('已退出导出进程的登记清理失败 error={}', type(error).__name__)
            self._runs.pop(handle.identity.runtime_token, None)

    async def wait(self, handle):
        run = self._runs.get(handle.identity.runtime_token)
        if run is None:
            # A reader may finish before its caller awaits; retain its completed outcome.
            return await asyncio.shield(handle.outcome_task)
        handle.outcome_task = run.reader
        return await asyncio.shield(run.reader)

    async def stop(self, handle, reason):
        run = self._runs.get(handle.identity.runtime_token)
        if run is None:
            return await self.wait(handle)
        async with run.lock:
            await self._terminate_confirmed(handle.process)
            if run.reader is not None:
                handle.outcome_task = run.reader
                return await asyncio.shield(run.reader)
            await self._retire(handle)
            return WorkerOutcome(exit_code=handle.process.returncode, error_code='worker_stopped')

    def close(self):
        if self._starting or self._runs or any(process.returncode is None for process in self._pending_processes):
            raise ExportRuntimeSafetyError('仍有导出进程未确认退出，拒绝释放实例锁')
        self._pending_processes.clear()
        if self._instance is not None:
            stream, self._instance = self._instance, None
            if sys.platform == 'win32':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            stream.close()
