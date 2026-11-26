"""User-facing task operations; process and file mechanisms stay behind their seams."""
import asyncio
from datetime import datetime, timezone
from uuid import uuid4
from app.exceptions import ConflictError, ServiceUnavailableError
from app.schemas.export_task import ExportTaskInput, ExportTaskView
from .async_cleanup import settle
from .files import ArtifactReadLease, ExportArtifactExpired
from app.repositories.export_task_repo import task_view
from app.services.export_tasks.selection import resolve_export_ids


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ExportTaskService:
    def __init__(self, repository, session_factory, files, coordinator, limits):
        self.repository = repository
        self.session_factory = session_factory
        self.files = files
        self.coordinator = coordinator
        self.limits = limits

    async def create(self, user, payload):
        if self.coordinator.background_admission_paused:
            raise ServiceUnavailableError('导出服务维护中，请稍后重试')
        existing = await self.repository.find_request(user.id, payload)
        if existing is not None:
            return await self.get(user.id, existing.id)
        if not await asyncio.to_thread(self.files.quota_available):
            raise ServiceUnavailableError('导出文件空间不足，请稍后重试')
        async with self.session_factory() as db:
            ids = await resolve_export_ids(db, payload.selection, self.limits.max_questions, user.id)
        task = await self.repository.enqueue(user.id, user.username, payload, ids, self.files.generation, utcnow())
        return task_view(task)

    async def get(self, user_id, task_id):
        task = await self.repository.get_owned(user_id, task_id)
        view = task_view(task)
        if task.status == 'succeeded':
            try:
                lease = await self._read_lease(task)
            except ExportArtifactExpired:
                await self.repository.invalidate_result(task.id, utcnow())
                return task_view(await self.repository.get_owned(user_id, task_id))
            else:
                lease.release()
                view.can_download = True
        return view

    async def list(self, user_id, page, page_size):
        result = await self.repository.list_owned(user_id, page, page_size)
        result.items = [await self.get(user_id, task.id) for task in result.items]
        return result

    async def cancel(self, user_id, task_id):
        return await self.repository.request_cancel(user_id, task_id, utcnow())

    async def _read_lease(self, task):
        future = asyncio.create_task(asyncio.to_thread(self.files.acquire_read, task))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            lease = await settle(future)
            lease.release()
            raise

    async def acquire_download(self, user_id: int, task_id: str) -> ArtifactReadLease:
        task = await self.repository.get_owned(user_id, task_id)
        return await self._read_lease(task)

    async def create_legacy(self, user, body) -> ExportTaskView:
        selection = ({'scope': 'selected', 'question_ids': body.question_ids} if body.question_ids is not None
            else {'scope': 'filtered', 'filters': body.filters} if body.filters is not None else {'scope': 'all'})
        return await self.create(user, ExportTaskInput(request_id=uuid4(), format=body.format,
                                                     selection=selection, watermark=body.watermark))

    async def cancel_and_wait(self, user_id, task_id, scheduler):
        try:
            await self.cancel(user_id, task_id)
        except ConflictError:
            pass  # A terminal completion won the transaction race.
        scheduler.notify()
        while True:
            task = await self.repository.get_owned(user_id, task_id)
            if task.status not in ('queued', 'running', 'cancelling'):
                return
            await asyncio.sleep(0.1)
