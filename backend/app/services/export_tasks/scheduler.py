"""One durable queue consumer, with a maintenance lease through real child exit."""
import asyncio
from datetime import datetime
from contextlib import suppress
from pathlib import Path
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from app.config import settings
from app.exceptions import AppError, ValidationError
from app.repositories.export_task_repo import ACTIVE, task_view
from app.schemas.export_task import ExportTaskView
from app.services.maintenance_service import MaintenanceRejected
from .contracts import WorkerSpec
from .files import HEX_ID
from .reader import prepare_export_database
from .runtime import ExportRuntimeSafetyError
from .restore_guard import ExportRestoreGuard
from .service import utcnow


class ExportTaskScheduler:
    def __init__(self, repository, files, runtime, coordinator, limits):
        self.repository, self.files, self.runtime = repository, files, runtime
        self.coordinator, self.limits = coordinator, limits
        self._wake = asyncio.Event()
        self._runner = None
        self._stopping = False
        self._ready = False
        self.unavailable_reason = None
        self._handle = None
        self._claim = None
        self.database_config = ({'db_type': 'sqlite', 'sqlite_path': str(Path(settings.SQLITE_PATH).resolve())}
            if settings.DB_TYPE == 'sqlite' else {'db_type': 'mysql', 'host': settings.MYSQL_HOST,
            'port': str(settings.MYSQL_PORT), 'user': settings.MYSQL_USER,
            'password': settings.MYSQL_PASSWORD, 'database': settings.MYSQL_DATABASE})

    @property
    def is_ready(self) -> bool:
        return self._ready and not self._stopping and self.unavailable_reason is None

    def notify(self) -> None:
        self._wake.set()

    async def _db(self, operation):
        for attempt in range(3):
            try:
                return await operation()
            except SQLAlchemyError:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.1 * (attempt + 1))

    async def start(self) -> None:
        if settings.APP_WORKER_COUNT != 1:
            raise ExportRuntimeSafetyError('普通导出任务仅支持单 worker 部署')
        if self._runner is not None:
            raise RuntimeError('导出调度器已启动')
        await asyncio.to_thread(self.files.initialize)
        self.runtime.acquire_instance_lock()
        try:
            # Must precede recovery: a database swap may have completed without revocation.
            ExportRestoreGuard(self.files, self.repository).check_startup()
            await self.runtime.recover_previous()
            await prepare_export_database(self.repository.session_factory)
            await self.reconcile(utcnow())
            self._ready = True
            self._runner = asyncio.create_task(self._loop(), name='export-task-scheduler')
        except BaseException:
            self.runtime.close()
            raise

    async def reconcile(self, now: datetime) -> None:
        tasks = await self._db(lambda: self.repository.recover(self.files.generation, now))
        for task in tasks:
            if task.status == 'succeeded':
                try:
                    lease = await asyncio.to_thread(self.files.acquire_read, task)
                    lease.release()
                except AppError:
                    await self._db(lambda: self.repository.invalidate_result(task.id, now))

    async def _cleanup(self):
        await self._db(lambda: self.repository.expire_and_prune(utcnow()))
        retained = await self._db(self.repository.retained_file_ids)
        def clean():
            # Files forgotten by pruning or a failed publish are still safely owned.
            for folder in self.files.root.iterdir():
                if HEX_ID.fullmatch(folder.name) and folder.name not in retained:
                    self.files.cleanup(folder.name)
        await asyncio.to_thread(clean)

    async def _loop(self):
        cleanup_at = asyncio.get_running_loop().time() + 60
        while not self._stopping:
            try:
                async with self.coordinator.background_scope('export'):
                    deadline = asyncio.get_running_loop().time() + self.limits.timeout_seconds
                    claim = await self._db(lambda: self.repository.claim_next(self.files.generation, utcnow()))
                    if claim is not None:
                        self._claim = claim
                        await self._execute(claim, deadline)
                        self._claim = None
                    if asyncio.get_running_loop().time() >= cleanup_at:
                        await self._cleanup()
                        cleanup_at = asyncio.get_running_loop().time() + 60
            except MaintenanceRejected:
                pass
            except SQLAlchemyError as error:
                # 数据库瞬时不可用（批量导入/备份把 SQLite 锁住）不能把调度器打死：
                # 它一旦退出，/api/health 会永远 503 unavailable，只能重启进程才恢复。
                # 本机实测过：一次正式导入在 21:34 把调度器停住，之后健康检查一直 503。
                logger.warning('导出调度遇到数据库暂不可用，2 秒后重试 error={}',
                               type(error).__name__)
                await asyncio.sleep(2)
                continue
            except Exception as error:
                self.unavailable_reason = type(error).__name__
                self._ready = False
                logger.error('导出调度停止 error={}', type(error).__name__)
                # _execute retains its background scope while a child is unconfirmed.
                return
            self._wake.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), 0.5)

    async def _execute(self, claim, deadline):
        handle = None
        try:
            directory = await asyncio.to_thread(self.files.prepare, claim)
            spec = WorkerSpec(claim=claim, work_dir=directory, upload_root=settings.upload_dir_path,
                              database_config=self.database_config, limits=self.limits)
            handle = await self.runtime.start(spec, deadline)
            self._handle = handle
            waiter = asyncio.create_task(self.runtime.wait(handle))
            progress_at = 0
            while True:
                clock = asyncio.get_running_loop().time()
                task = await self._db(lambda: self.repository.get_owned(claim.user_id, claim.task_id))
                if task.status == 'cancelling':
                    break
                if self._stopping or clock >= deadline:
                    reason = 'server_shutdown' if self._stopping else 'export_timeout'
                    await self._db(lambda: self.repository.request_stop(claim, reason, utcnow()))
                    break
                if handle.progress is not None and clock >= progress_at:
                    try:
                        await self._db(lambda: self.repository.update_progress(claim, handle.progress))
                    except ValidationError:
                        await self._db(lambda: self.repository.request_stop(claim, 'worker_protocol', utcnow()))
                        break
                    progress_at = clock + 1
                if waiter.done():
                    break
                try:
                    if await asyncio.to_thread(self.files.usage_bytes) > self.limits.disk_bytes:
                        await self._db(lambda: self.repository.request_stop(claim, 'disk_budget', utcnow()))
                        break
                except FileNotFoundError:
                    # An atomic progress/spec temporary has just been renamed.
                    pass
                await asyncio.wait({waiter}, timeout=min(0.5, max(0, deadline - clock)))
            task = await self._db(lambda: self.repository.get_owned(claim.user_id, claim.task_id))
            if task.status == 'cancelling':
                await self.runtime.stop(handle, task.error_code or 'cancel')
            outcome = await waiter
            # Runtime.wait confirms exit; only now may publish/terminal commit release occupancy.
            if handle.process.returncode is None:
                raise ExportRuntimeSafetyError('工作进程尚未退出')
            if task.status == 'cancelling':
                await self._finish_stop(claim, task.error_code)
            elif outcome.exit_code == 0 and outcome.result is not None and outcome.error_code is None:
                if asyncio.get_running_loop().time() >= deadline:
                    await self.repository.request_stop(claim, 'export_timeout', utcnow())
                    await self._finish_stop(claim, 'export_timeout')
                else:
                    result = await asyncio.to_thread(self.files.publish, claim, f'result.{claim.format}.part')
                    if result.size_bytes != outcome.result.size_bytes or result.sha256 != outcome.result.sha256:
                        raise RuntimeError('工作结果与发布校验不一致')
                    if asyncio.get_running_loop().time() >= deadline:
                        await self._db(lambda: self.repository.request_stop(claim, 'export_timeout', utcnow()))
                        await self._finish_stop(claim, 'export_timeout')
                    elif not await self._db(lambda: self.repository.finish(claim, 'succeeded', result, None, utcnow())):
                        task = await self._db(lambda: self.repository.get_owned(claim.user_id, claim.task_id))
                        if task.status == 'cancelling':
                            await self._finish_stop(claim, task.error_code)
            else:
                await self._db(lambda: self.repository.finish(claim, 'failed', None,
                    outcome.error_code or 'worker_failed', utcnow()))
        except Exception as error:
            if self.runtime.has_unconfirmed_processes:
                try:
                    await self.runtime.confirm_exit_all()
                except Exception as stop_error:
                    self._ready = False
                    self.unavailable_reason = 'worker_exit_unconfirmed'
                    self.coordinator.hold_unavailable('导出进程退出未确认')
                    logger.error('导出进程退出未确认 error={}', type(stop_error).__name__)
                    # Do not drop background occupancy or the instance lock.
                    while self.runtime.has_unconfirmed_processes:
                        await asyncio.sleep(0.5)
                        with suppress(Exception):
                            await self.runtime.confirm_exit_all()
            await self._db(lambda: self.repository.finish(claim, 'failed', None,
                'export_timeout' if isinstance(error, TimeoutError) else 'worker_failed', utcnow()))
        finally:
            self._handle = None

    async def _finish_stop(self, claim, code):
        status = 'timed_out' if code == 'export_timeout' else ('failed' if code else 'cancelled')
        await self._db(lambda: self.repository.finish(claim, status, None, code, utcnow()))

    async def wait_terminal(self, task_id: str, deadline: float) -> ExportTaskView:
        # Caller already authorized the task; repository still applies owner checks.
        from sqlalchemy import select
        from app.models.export_task import ExportTask
        async with self.repository.session_factory() as db:
            owner = (await db.execute(select(ExportTask.user_id).where(ExportTask.id == task_id))).scalar_one()
        while asyncio.get_running_loop().time() < deadline:
            task = await self.repository.get_owned(owner, task_id)
            if task.status not in ACTIVE:
                return task_view(task)
            if not self.is_ready:
                raise ExportRuntimeSafetyError('导出调度不可用')
            await asyncio.sleep(min(0.1, max(0, deadline - asyncio.get_running_loop().time())))
        raise TimeoutError('导出等待超时')

    async def shutdown(self) -> None:
        self._stopping = True
        self.notify()
        if self._runner is not None:
            await asyncio.shield(self._runner)
            self._runner = None
        self._ready = False
        self.runtime.close()
