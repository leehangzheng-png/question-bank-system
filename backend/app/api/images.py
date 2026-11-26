"""Image drafts, ownership, safe access and durable reclamation."""
from __future__ import annotations
import asyncio
import logging
import mimetypes
import re
from datetime import datetime, timezone
from pathlib import Path
from fastapi import APIRouter, Depends, File, UploadFile, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.models.smart_doc_session import SmartDocSession
from app.api.upload_route import SafeUploadRoute
from app.config import settings
from app.dependencies import get_admin_user, get_optional_user
from app.database import get_db
from app.models.user import User
from app.exceptions import BadRequestError, NotFoundError
from app.schemas.common import ApiResponse
from app.services.image_service import image_service
from app.services import image_lifecycle as lifecycle
from app.services.upload_budget import read_upload_limited
from app.services.asset_paths import UnsafeImagePath, resolve_image_path
from app.services import thumbnails

logger = logging.getLogger(__name__)

router=APIRouter(route_class=SafeUploadRoute)
MAX_UPLOAD_SIZE=settings.MAX_UPLOAD_SIZE_MB*1024*1024
ALLOWED_EXTENSIONS={'.png','.jpg','.jpeg','.gif','.webp','.bmp'}


class DraftCreate(BaseModel):
    question_id: int | None = Field(default=None,strict=True,gt=0)
    base_updated_at: datetime | None = None
    base_revision: int | None = Field(default=None,strict=True,ge=0)


def _safe_image_path(question_id:int,filename:str)->Path:
    if not filename or any(part in filename for part in ('/','\\','\x00')):
        raise BadRequestError('非法文件路径')
    try:
        return resolve_image_path(settings.upload_dir_path,f'q/{question_id}/{filename}')
    except UnsafeImagePath as exc:
        raise BadRequestError('非法文件路径') from exc


def draft_data(draft):
    return {'id':draft.id,'question_id':draft.question_id,'expires_at':draft.expires_at}


async def read_upload(file):
    if not file.filename:
        raise BadRequestError('未选择文件')
    if Path(file.filename).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise BadRequestError('不支持的图片格式，支持: png, jpg, jpeg, gif, webp, bmp')
    return await read_upload_limited(file,MAX_UPLOAD_SIZE)


@router.post('/drafts',response_model=ApiResponse[dict])
async def create_image_draft(body:DraftCreate,db:AsyncSession=Depends(get_db),current_user:User=Depends(get_admin_user)):
    draft=await lifecycle.create_draft(db,current_user.id,body.question_id,body.base_updated_at,body.base_revision)
    return ApiResponse.ok(data=draft_data(draft))


@router.post('/drafts/{draft_id}/renew',response_model=ApiResponse[dict])
async def renew_image_draft(draft_id:str,db:AsyncSession=Depends(get_db),current_user:User=Depends(get_admin_user)):
    draft=await lifecycle.renew_draft(db,draft_id,current_user.id)
    return ApiResponse.ok(data=draft_data(draft))


@router.delete('/drafts/{draft_id}',response_model=ApiResponse)
async def cancel_image_draft(draft_id:str,db:AsyncSession=Depends(get_db),current_user:User=Depends(get_admin_user)):
    await lifecycle.cancel_draft(db,draft_id,current_user.id)
    return ApiResponse.ok(msg='图片草稿已关闭')


@router.post('/drafts/{draft_id}/upload',response_model=ApiResponse[dict])
async def upload_draft_image(draft_id:str,file:UploadFile=File(...),seq:int=Query(default=0,ge=0),
                             db:AsyncSession=Depends(get_db),current_user:User=Depends(get_admin_user)):
    path=await lifecycle.upload(db,draft_id,current_user.id,await read_upload(file),seq)
    return ApiResponse.ok(data={'path':path,'url':image_service.get_url(path),'seq':seq},msg='上传成功')


@router.post('/upload/{question_id}',response_model=ApiResponse[dict])
async def upload_image(question_id:int,file:UploadFile=File(...),seq:int=Query(default=0,ge=0),
                       db:AsyncSession=Depends(get_db),current_user:User=Depends(get_admin_user)):
    data=await read_upload(file)
    # Keep invalid image budget errors before the question-existence check.
    from app.services.image_validation import validate_image
    await asyncio.to_thread(validate_image,data)
    draft=await lifecycle.create_draft(db,current_user.id,question_id)
    path=await lifecycle.upload(db,draft.id,current_user.id,data,seq)
    return ApiResponse.ok(data={'path':path,'url':image_service.get_url(path),'seq':seq},msg='上传成功')


@router.delete('/{question_id}/{filename:path}',response_model=ApiResponse)
async def delete_image(question_id:int,filename:str,db:AsyncSession=Depends(get_db),current_user:User=Depends(get_admin_user)):
    safe=_safe_image_path(question_id,filename)
    await lifecycle.delete_pending(db,f'q/{question_id}/{safe.name}',current_user.id)
    return ApiResponse.ok(msg='图片已进入安全回收队列')


@router.post('/cleanup',response_model=ApiResponse)
async def cleanup_orphan_images(current_user:User=Depends(get_admin_user)):
    # Auth's read transaction must be released before an independent writer.
    removed=await lifecycle.reap()
    return ApiResponse.ok(data={'removed':removed},msg=f'已清理 {removed} 个未引用图片文件')


def document_preview_path(reference: str) -> Path:
    if not re.fullmatch(r'smart_doc/[0-9a-f]{32}/img_(?:0|[1-9][0-9]{0,8})\.png', reference):
        raise UnsafeImagePath('Invalid document preview path')
    root=settings.upload_dir_path.resolve()
    candidate=root
    for part in reference.split('/'):
        candidate=candidate/part
        if candidate.is_symlink():
            raise UnsafeImagePath('Document preview symlink')
    if not candidate.resolve().is_relative_to(root):
        raise UnsafeImagePath('Document preview outside upload root')
    return candidate


async def document_preview_visible(reference,db,user):
    if user is None:
        return False
    session_id=reference.split('/')[1]
    session=await db.scalar(select(SmartDocSession).where(SmartDocSession.id==session_id))
    if session is None or session.user_id!=user.id or '/uploads/'+reference not in session.image_urls:
        return False
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    if session.status=='ready':
        return session.expires_at>now
    return session.status=='confirming' and session.lease_until is not None and session.lease_until>now


async def image_response(reference,db,user,thumb=None):
    try:
        is_document=reference.startswith('smart_doc/')
        safe=document_preview_path(reference) if is_document else resolve_image_path(settings.upload_dir_path,reference)
        # Open before authorization; an open reader never observes a deleted path
        # between the permission check and actual FileResponse opening.
        file=await asyncio.to_thread(safe.open,'rb')
    except (UnsafeImagePath,OSError) as exc:
        raise NotFoundError('图片不存在') from exc
    try:
        allowed=await document_preview_visible(reference,db,user) if is_document else await lifecycle.visible(db,reference,user.id if user else None)
    except BaseException:
        await asyncio.to_thread(file.close)
        raise
    if not allowed:
        await asyncio.to_thread(file.close)
        raise NotFoundError('图片不存在')
    media_type=mimetypes.guess_type(str(safe))[0] or 'application/octet-stream'
    if thumb is not None and not is_document:
        # 列表里的缩略图只是省流量：生成失败就回退原图，不让一张坏图把整页变成错误
        try:
            target=await asyncio.to_thread(thumbnails.ensure,reference,file,thumb)
        except thumbnails.ThumbnailUnavailable as exc:
            # Pillow 可能已经读走了一段，回退原图前必须把游标放回去
            await asyncio.to_thread(file.seek,0)
            logger.warning('缩略图生成失败，回退原图: %s — %s',reference,exc)
        except Exception as exc:  # 缩略图只是省流量，任何失败都不该让整页 500
            await asyncio.to_thread(file.seek,0)
            logger.warning('缩略图生成异常，回退原图: %s — %r',reference,exc)
        else:
            await asyncio.to_thread(file.close)
            file=await asyncio.to_thread(target.open,'rb')
            media_type='image/webp'
    async def chunks():
        try:
            while data:=await asyncio.to_thread(file.read,65536):
                yield data
        finally:
            await asyncio.to_thread(file.close)
    return StreamingResponse(chunks(),media_type=media_type,
        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@router.get('/{question_id}/{filename:path}')
async def get_image(question_id:int,filename:str,db:AsyncSession=Depends(get_db),current_user:User|None=Depends(get_optional_user)):
    safe=_safe_image_path(question_id,filename)
    return await image_response(f'q/{question_id}/{safe.name}',db,current_user)
