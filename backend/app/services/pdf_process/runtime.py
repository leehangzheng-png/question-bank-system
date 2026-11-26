"""One owned PDF process; confirm exit before releasing its private files."""
import asyncio
import os
from pathlib import Path
import shutil
import sys
import tempfile
from uuid import uuid4

from pydantic import ValidationError as ModelError

from app.exceptions import BadRequestError, PayloadTooLargeError, ServiceUnavailableError, ValidationError
from app.services.export_tasks.async_cleanup import settle
from app.services.export_tasks.files import check_path
from app.services.export_tasks.runtime import platform_api, process_identity
from app.services.image_lifecycle import complete_thread
from .contracts import MANIFEST_BYTES, PdfManifest, PdfReady, validate_metadata
from .recovery import write_owner


class PdfRuntimeSafetyError(ServiceUnavailableError):
    """Retain admission and private files until owned cleanup is confirmed."""


class PdfProcessRuntime:
    def __init__(self, limits, *, temp_root=None):
        self.limits = limits
        self.base = Path(temp_root or tempfile.gettempdir()).resolve()
        self.work_dir = None
        self.process = None
        self.anchor = None
        self.guard = None
        self.identity = None
        self.token = uuid4().hex
        self._cleanup_lock = asyncio.Lock()
        self._preparation = None
        self._spawn_task = None
        self._reading = None
        self._owner_write = None
        self._closing = False

    @property
    def needs_recovery(self):
        return self.work_dir is not None or (self.process is not None and self.process.returncode is None)

    def _prepare(self, source):
        self.work_dir = Path(tempfile.mkdtemp(prefix='qbank-pdf-', dir=self.base))
        check_path(self.work_dir)
        write_owner(self.work_dir, self.token)
        maximum = self.limits.budget_settings['SMART_DOC_MAX_UPLOAD_MB'] * 1024**2
        total = 0
        with Path(source).open('rb') as incoming, (self.work_dir / 'source.pdf').open('xb') as outgoing:
            while chunk := incoming.read(min(256 * 1024, maximum - total + 1)):
                total += len(chunk)
                if total > maximum:
                    raise PayloadTooLargeError('PDF文件超过上传预算，请拆分文档')
                outgoing.write(chunk)
        encoded = self.limits.model_dump_json().encode('utf-8')
        if len(encoded) > 16384:
            raise PdfRuntimeSafetyError('PDF进程启动参数超过预算')
        (self.work_dir / 'spec.json').write_bytes(encoded)

    def _command(self):
        executable = sys._base_executable if sys.platform == 'win32' else sys.executable
        return [executable, '-m', 'app.services.pdf_process.bootstrap', str(self.work_dir),
                str(os.getpid()), process_identity(os.getpid()), self.token, str(self.limits.memory_bytes)]

    async def _before_guard(self):
        """Internal regression seam, never chosen through HTTP."""

    async def _write_owner(self, **values):
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        self._owner_write = asyncio.create_task(asyncio.to_thread(
            write_owner, self.work_dir, self.token, **values))
        await asyncio.shield(self._owner_write)

    async def _before_go(self):
        """The worker cannot load native libraries before this stage."""

    def _attach_guard(self):
        api = platform_api()
        self.anchor = (api.WindowsProcess.open(self.process.pid) if sys.platform == 'win32'
                       else api.LinuxProcess.open(self.process.pid,
                                                 expected_identity=self.identity.created_identity))
        if (self.anchor is None or self.anchor.identity != self.identity.created_identity
                or not self.anchor.alive()):
            raise PdfRuntimeSafetyError('PDF工作进程身份已变化')
        if sys.platform == 'win32':
            self.guard = api.WindowsJob(self.limits.memory_bytes)
            self.guard.attach(self.anchor)

    async def _start(self, deadline):
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        platform_api()  # Fail closed on unsupported platforms.
        environment = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
        if sys.platform == 'win32':
            paths = [str(Path(sys.prefix) / 'Lib/site-packages'), environment.get('PYTHONPATH', '')]
            environment['PYTHONPATH'] = os.pathsep.join(filter(None, paths))
        environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1',
                           OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
                           NUMEXPR_NUM_THREADS='1', TMP=str(self.work_dir), TEMP=str(self.work_dir),
                           TMPDIR=str(self.work_dir), MPLCONFIGDIR=str(self.work_dir / 'mpl-cache'),
                           AI_API_KEY='', VISION_AI_API_KEY='')
        await self._write_owner(spawning=True)
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            *self._command(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=16384, env=environment,
            cwd=Path(__file__).resolve().parents[3], close_fds=True))
        self._spawn_task = spawn
        try:
            self.process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            # Even cancellation during CreateProcess leaves us owning its child.
            self.process = await settle(spawn)
            raise
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        async with asyncio.timeout(min(5, max(.001, deadline - asyncio.get_running_loop().time()))):
            ready = await self.process.stdout.readline()
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        if len(ready) > 16384:
            raise BadRequestError('PDF进程握手超过预算')
        try:
            self.identity = PdfReady.model_validate_json(ready)
        except ModelError as exc:
            raise BadRequestError('PDF工作进程未建立保护，请稍后重试') from exc
        if self.identity.pid != self.process.pid or self.identity.token != self.token:
            raise PdfRuntimeSafetyError('PDF工作进程握手身份不匹配')
        await self._write_owner(spawning=True, child=self.identity)
        await self._before_guard()
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        self._attach_guard()
        await self._before_go()
        if self._closing:
            raise BadRequestError('PDF解析已取消或服务正在关闭')
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        self.process.stdin.write(f'GO {self.token}\n'.encode('ascii'))
        await self.process.stdin.drain()
        self.process.stdin.close()

    def _read_regular(self, name, maximum):
        try:
            path = check_path(self.work_dir / name)
            if not path.is_file():
                raise BadRequestError('PDF解析结果文件无效')
            if path.stat().st_size > maximum:
                raise PayloadTooLargeError('PDF解析结果超过输出预算，请拆分文档')
            with path.open('rb') as stream:
                data = stream.read(maximum + 1)
        except (OSError, RuntimeError, ValidationError) as exc:
            raise BadRequestError('PDF解析结果文件缺失或无效') from exc
        if len(data) > maximum:
            raise PayloadTooLargeError('PDF解析结果超过输出预算，请拆分文档')
        return data

    def _read_result(self):
        try:
            manifest = PdfManifest.model_validate_json(self._read_regular('result.json', MANIFEST_BYTES))
        except (ModelError, OSError, ValueError) as exc:
            raise BadRequestError('PDF解析结果缺失或无效，请检查文件后重试') from exc
        if manifest.state == 'error':
            error = {400: BadRequestError, 413: PayloadTooLargeError, 422: ValidationError}[manifest.status_code]
            raise error(manifest.message or 'PDF解析失败，请拆分文档')
        try:
            validate_metadata(manifest.metadata, manifest.image_count, self.limits.budget_settings)
        except (ModelError, ValueError) as exc:
            raise BadRequestError('PDF来源信息无效，请检查文件后重试') from exc
        maximum = self.limits.budget_settings['MAX_UPLOAD_SIZE_MB'] * 1024**2
        total_maximum = self.limits.budget_settings['SMART_DOC_SESSION_MAX_MB'] * 1024**2
        images, total = [], 0
        for index in range(manifest.image_count):
            data = self._read_regular(f'image-{index}.bin', min(maximum, total_maximum - total))
            total += len(data)
            images.append(data)
        from app.services.smart_doc_parser import ExtractedDocument
        return ExtractedDocument(manifest.text, images, manifest.metadata)

    async def extract(self, source, *, deadline=None):
        loop = asyncio.get_running_loop()
        deadline = min(deadline if deadline is not None else float('inf'),
                       loop.time() + self.limits.timeout_seconds)
        if deadline <= loop.time():
            raise BadRequestError('PDF解析超时，请拆分文件后重试')
        try:
            self._preparation = asyncio.create_task(asyncio.to_thread(self._prepare, source))
            await asyncio.shield(self._preparation)
            if loop.time() >= deadline:
                raise TimeoutError
            async with asyncio.timeout(max(.001, deadline - loop.time())):
                await self._start(deadline)
            async with asyncio.timeout(max(.001, deadline - loop.time())):
                await self.process.wait()
            if self.process.returncode == 124:
                raise TimeoutError
            if self.process.returncode != 0:
                raise BadRequestError('PDF解析进程异常退出，请检查文件或拆分后重试')
            if self._closing:
                raise BadRequestError('PDF解析已取消或服务正在关闭')
            self._reading = asyncio.create_task(complete_thread(self._read_result))
            result = await asyncio.shield(self._reading)
            if loop.time() >= deadline:
                raise TimeoutError
            return result
        except TimeoutError as exc:
            raise BadRequestError('PDF解析超时，请拆分文件后重试') from exc
        except (OSError, RuntimeError) as exc:
            raise PdfRuntimeSafetyError('无法完成受控PDF解析，请稍后重试') from exc
        finally:
            await settle(self.finish())

    async def finish(self):
        self._closing = True
        async with self._cleanup_lock:
            if self._preparation is not None:
                await asyncio.gather(self._preparation, return_exceptions=True)
            if self._reading is not None:
                await asyncio.gather(self._reading, return_exceptions=True)
            if self._owner_write is not None:
                await asyncio.gather(self._owner_write, return_exceptions=True)
            if self._spawn_task is not None:
                spawned = await asyncio.gather(self._spawn_task, return_exceptions=True)
                if not isinstance(spawned[0], BaseException):
                    self.process = spawned[0]
            if self.process is not None and self.process.returncode is None:
                try:
                    if self.anchor is not None:
                        await asyncio.to_thread(self.anchor.terminate_and_wait, 3)
                    else:
                        self.process.kill()
                    async with asyncio.timeout(3):
                        await self.process.wait()
                except (OSError, RuntimeError, TimeoutError) as exc:
                    raise PdfRuntimeSafetyError('无法确认PDF进程退出，已保留处理槽和临时文件') from exc
            if self.process is not None and self.process.returncode is None:
                raise PdfRuntimeSafetyError('PDF进程尚未退出')
            if self.guard is not None:
                self.guard.close()
                self.guard = None
            if self.anchor is not None:
                self.anchor.close()
                self.anchor = None
            if self.work_dir is not None:
                directory = self.work_dir
                if directory.parent != self.base or not directory.name.startswith('qbank-pdf-'):
                    raise PdfRuntimeSafetyError('PDF临时目录不属于本次解析')
                try:
                    await complete_thread(shutil.rmtree, check_path(directory))
                except (OSError, RuntimeError, ValidationError) as exc:
                    raise PdfRuntimeSafetyError('PDF临时目录清理未完成，已保留处理槽等待重试') from exc
                self.work_dir = None
