"""Legacy file responses consume the same bounded queue as task requests."""
import asyncio
from typing import Literal
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.export_tasks import download_response, get_export_task_service
from app.database import get_db
from app.dependencies import get_current_user
from app.exceptions import ClientDisconnectedError, ConflictError, GatewayTimeoutError
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.export_task import ExportFilters, ExportSelection, LegacyExportInput, PositiveId
from app.services.export_tasks.async_cleanup import settle
from app.services.export_service import preview_count
from app.services.export_tasks.service import ExportTaskService
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


class PreviewCountInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: Literal['all', 'filtered', 'selected'] | None = None
    question_ids: list[PositiveId] | None = None
    filters: ExportFilters | None = None

    def selection(self):
        scope = self.scope or ('selected' if self.question_ids is not None else
                              'filtered' if self.filters is not None else 'all')
        return ExportSelection(scope=scope, question_ids=self.question_ids, filters=self.filters)

    @model_validator(mode='after')
    def validate_selection(self):
        self.selection()
        return self


class PreviewCountView(BaseModel):
    count: int


async def disconnected(request):
    while True:
        message = await request.receive()
        if message['type'] == 'http.disconnect':
            return


@router.post('/', response_class=FileResponse)
async def create_export(body: LegacyExportInput, request: Request,
    current_user: User = Depends(get_current_user), service: ExportTaskService = Depends(get_export_task_service)):
    scheduler = request.app.state.export_scheduler
    deadline = asyncio.get_running_loop().time() + service.limits.timeout_seconds
    creation = asyncio.create_task(service.create_legacy(current_user, body))
    task = None
    waiting = monitoring = None
    try:
        task = await asyncio.shield(creation)
        scheduler.notify()
        waiting = asyncio.create_task(scheduler.wait_terminal(task.id, deadline))
        monitoring = asyncio.create_task(disconnected(request))
        done, _ = await asyncio.wait({waiting, monitoring}, return_when=asyncio.FIRST_COMPLETED)
        if monitoring in done:
            await settle(service.cancel_and_wait(current_user.id, task.id, scheduler))
            raise ClientDisconnectedError('客户端已断开')
        final = await waiting
        if final.status == 'timed_out':
            raise GatewayTimeoutError('导出等待超时，请稍后重试')
        if final.status != 'succeeded':
            raise ConflictError('导出未完成，请重新创建')
        return await download_response(service, current_user.id, task.id, request)
    except TimeoutError:
        if task is not None:
            await settle(service.cancel_and_wait(current_user.id, task.id, scheduler))
        raise GatewayTimeoutError('导出等待超时，请稍后重试')
    except asyncio.CancelledError:
        if task is None:
            task = await settle(creation)
        await settle(service.cancel_and_wait(current_user.id, task.id, scheduler))
        raise
    finally:
        pending = [item for item in (waiting, monitoring) if item is not None]
        for item in pending:
            if not item.done():
                item.cancel()
        if pending:
            await settle(asyncio.gather(*pending, return_exceptions=True))


@router.post('/preview-count', response_model=ApiResponse[PreviewCountView])
async def get_preview_count(body: PreviewCountInput, current_user: User = Depends(get_current_user),
                            db: AsyncSession = Depends(get_db)):
    return ApiResponse.ok(PreviewCountView(count=await preview_count(db, body.selection(), current_user.id)))
