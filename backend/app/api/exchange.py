"""Administrator-only portable question package imports."""
from fastapi import APIRouter, Depends, File, Form, UploadFile

from app.api.upload_route import SafeUploadRoute
from app.dependencies import get_admin_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.exchange import ExchangePreview
from app.schemas.import_schema import ImportResultResponse
from app.services import exchange_import
from app.services.exchange_package import MAX_ARCHIVE_BYTES
from app.services.upload_budget import read_upload_limited

router = APIRouter(route_class=SafeUploadRoute)


@router.post('/preview', response_model=ApiResponse[ExchangePreview])
async def preview_package(file: UploadFile = File(...), user: User = Depends(get_admin_user)):
    data = await read_upload_limited(file, MAX_ARCHIVE_BYTES)
    return ApiResponse.ok(data=await exchange_import.preview(data, file.filename or ''))


@router.post('/confirm', response_model=ApiResponse[ImportResultResponse])
async def confirm_package(file: UploadFile = File(...),
        source_fingerprint: str = Form(..., min_length=64, max_length=64, pattern=r'^[0-9a-f]{64}$'),
        user: User = Depends(get_admin_user)):
    data = await read_upload_limited(file, MAX_ARCHIVE_BYTES)
    return ApiResponse.ok(data=ImportResultResponse(**await exchange_import.confirm(
        data, file.filename or '', source_fingerprint, user.id)))
