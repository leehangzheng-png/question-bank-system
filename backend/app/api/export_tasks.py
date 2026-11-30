"""Only owners can observe tasks or lease their private output files."""
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from app.dependencies import get_current_user
from app.exceptions import ServiceUnavailableError
from app.models.user import User
from app.middleware.export_leases import LEASE_SCOPE_KEY
from app.schemas.common import ApiResponse, PaginatedData
from app.schemas.export_task import ExportTaskInput, ExportTaskView
from app.services.export_tasks.service import ExportTaskService
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


def get_export_task_service(request: Request) -> ExportTaskService:
    scheduler = getattr(request.app.state, 'export_scheduler', None)
    service = getattr(request.app.state, 'export_task_service', None)
    if scheduler is None or service is None or not scheduler.is_ready:
        raise ServiceUnavailableError('导出任务服务尚未就绪，请稍后重试')
    return service


class LeasedFileResponse(FileResponse):
    def __init__(self, lease, **kwargs):
        self.lease = lease
        super().__init__(lease.path, **kwargs)

    async def __call__(self, scope, receive, send):
        delegated = LEASE_SCOPE_KEY in scope
        # A delegated pathsend may return before the server has read the file.
        scope = {**scope, 'extensions': {key: value for key, value in scope.get('extensions', {}).items()
                                       if key != 'http.response.pathsend'}}
        try:
            await super().__call__(scope, receive, send)
        finally:
            if not delegated:
                self.lease.release()


async def download_response(service, user_id, task_id, request):
    task = await service.repository.get_owned(user_id, task_id)
    lease = await service.acquire_download(user_id, task_id)
    if LEASE_SCOPE_KEY in request.scope:
        request.scope[LEASE_SCOPE_KEY].append(lease)
    try:
        return LeasedFileResponse(lease, filename=task.result_filename,
            media_type=task.result_content_type, headers={'Content-Length': str(task.result_size_bytes)})
    except BaseException:
        lease.release()
        raise


@router.post('', status_code=202, response_model=ApiResponse[ExportTaskView])
async def create_task(body: ExportTaskInput, request: Request,
    current_user: User = Depends(get_current_user), service: ExportTaskService = Depends(get_export_task_service)):
    task = await service.create(current_user, body)
    request.app.state.export_scheduler.notify()
    return ApiResponse.ok(task)


@router.get('', response_model=ApiResponse[PaginatedData[ExportTaskView]])
async def list_tasks(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50),
    current_user: User = Depends(get_current_user), service: ExportTaskService = Depends(get_export_task_service)):
    return ApiResponse.ok(await service.list(current_user.id, page, page_size))


@router.get('/{task_id}', response_model=ApiResponse[ExportTaskView])
async def read_task(task_id: str, current_user: User = Depends(get_current_user),
    service: ExportTaskService = Depends(get_export_task_service)):
    return ApiResponse.ok(await service.get(current_user.id, task_id))


@router.post('/{task_id}/cancel', response_model=ApiResponse[ExportTaskView])
async def cancel_task(task_id: str, request: Request, response: Response,
    current_user: User = Depends(get_current_user), service: ExportTaskService = Depends(get_export_task_service)):
    task = await service.cancel(current_user.id, task_id)
    request.app.state.export_scheduler.notify()
    response.status_code = 202 if task.status == 'cancelling' else 200
    return ApiResponse.ok(task)


@router.get('/{task_id}/download', response_class=FileResponse)
async def download_task(task_id: str, request: Request, current_user: User = Depends(get_current_user),
    service: ExportTaskService = Depends(get_export_task_service)):
    return await download_response(service, current_user.id, task_id, request)
