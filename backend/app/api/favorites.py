"""收藏夹 API — 夹 CRUD、收藏/取消、备注、排序、批量状态。

所有端点都要求登录，且只允许操作自己的收藏夹（别人的夹一律 404）。
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.exceptions import NotFoundError
from app.models.favorite import FavoriteItem
from app.models.user import User
from app.repositories.favorite_repo import favorite_repo
from app.schemas.common import ApiResponse, PaginatedData
from app.schemas.favorite import (
    FavoriteStatus,
    FolderCreate,
    FolderShareCreate,
    FolderShareView,
    FolderUpdate,
    FolderView,
    ItemCreate,
    ItemUpdate,
    ItemView,
    ReorderRequest,
)
from app.services.auth_service import hash_password
from app.services.password_work import run_password_work
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


def _folder_view(folder, count: int) -> FolderView:
    return FolderView(id=folder.id, name=folder.name, note=folder.note, sort=folder.sort,
                      items_count=count, created_at=folder.created_at, updated_at=folder.updated_at)


@router.get('/folders', response_model=ApiResponse[list[FolderView]])
async def list_folders(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = await favorite_repo.list_folders(db, current_user.id)
    return ApiResponse.ok(data=[_folder_view(folder, count) for folder, count in rows])


@router.post('/folders', response_model=ApiResponse[FolderView])
async def create_folder(
    body: FolderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    folder = await favorite_repo.create_folder(db, current_user.id, body.name, body.note)
    return ApiResponse.ok(data=_folder_view(folder, 0), msg='收藏夹已创建')


@router.patch('/folders/{folder_id}', response_model=ApiResponse[FolderView])
async def update_folder(
    folder_id: Annotated[int, Path(gt=0)],
    body: FolderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    folder = await favorite_repo.get_folder(db, folder_id, current_user.id)
    folder = await favorite_repo.update_folder(
        db, folder, name=body.name, note=body.note,
        note_provided='note' in body.model_fields_set, sort=body.sort)
    counts = dict((f.id, c) for f, c in await favorite_repo.list_folders(db, current_user.id))
    return ApiResponse.ok(data=_folder_view(folder, counts.get(folder.id, 0)), msg='收藏夹已更新')


@router.delete('/folders/{folder_id}', response_model=ApiResponse)
async def delete_folder(
    folder_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    folder = await favorite_repo.get_folder(db, folder_id, current_user.id)
    await favorite_repo.delete_folder(db, folder)
    return ApiResponse.ok(msg='收藏夹已删除')


@router.get('/folders/{folder_id}/items', response_model=ApiResponse[PaginatedData[ItemView]])
async def list_items(
    folder_id: Annotated[int, Path(gt=0)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await favorite_repo.get_folder(db, folder_id, current_user.id)
    rows, total = await favorite_repo.list_items(db, folder_id, page, page_size)
    items = [ItemView(
        id=item.id, folder_id=item.folder_id, question_id=item.question_id, note=item.note,
        sort=item.sort, created_at=item.created_at,
        type=question.type, content=question.content or '',
        options=list(question.options_list) if question.options_list else None,
        images=list(question.images) if question.images else None,
        difficulty=question.difficulty, answer_status=question.answer_status,
        subject_name=subject_name,
    ) for item, question, subject_name in rows]
    return ApiResponse.ok(data=PaginatedData(items=items, total=total, page=page, page_size=page_size))


@router.post('/items', response_model=ApiResponse)
async def add_item(
    body: ItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    folder = await favorite_repo.get_folder(db, body.folder_id, current_user.id)
    item, created = await favorite_repo.add_item(db, folder, body.question_id, body.note)
    return ApiResponse.ok(
        data={'id': item.id, 'folder_id': item.folder_id, 'question_id': item.question_id,
              'note': item.note, 'sort': item.sort, 'created': created},
        msg='已收藏' if created else '已在收藏夹中')


@router.patch('/items/{item_id}', response_model=ApiResponse)
async def update_item(
    item_id: Annotated[int, Path(gt=0)],
    body: ItemUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    item = await favorite_repo.get_item(db, item_id, current_user.id)
    if 'note' in body.model_fields_set:
        item.note = body.note
    if body.sort is not None:
        item.sort = body.sort
    await db.flush()
    return ApiResponse.ok(data={'id': item.id, 'note': item.note, 'sort': item.sort}, msg='收藏已更新')


@router.delete('/items/{folder_id}/{question_id}', response_model=ApiResponse)
async def remove_item(
    folder_id: Annotated[int, Path(gt=0)],
    question_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await favorite_repo.get_folder(db, folder_id, current_user.id)
    item = await db.scalar(select(FavoriteItem).where(
        FavoriteItem.folder_id == folder_id, FavoriteItem.question_id == question_id))
    if item is None:
        raise NotFoundError('收藏记录不存在')
    await favorite_repo.remove_item(db, item)
    return ApiResponse.ok(msg='已取消收藏')


@router.post('/items/reorder', response_model=ApiResponse)
async def reorder_items(
    body: ReorderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await favorite_repo.get_folder(db, body.folder_id, current_user.id)
    await favorite_repo.reorder(db, body.folder_id, body.item_ids)
    return ApiResponse.ok(msg='排序已保存')


@router.get('/status', response_model=ApiResponse[list[FavoriteStatus]])
async def favorite_status(
    question_ids: str = Query(default='', max_length=5000),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ids: list[int] = []
    for raw in question_ids.split(','):
        raw = raw.strip()
        if not raw:
            continue
        if not raw.isdigit() or int(raw) <= 0:
            continue
        ids.append(int(raw))
        if len(ids) >= 500:
            break
    status = await favorite_repo.status(db, current_user.id, ids)
    return ApiResponse.ok(data=[FavoriteStatus(question_id=qid, folder_ids=fids)
                                for qid, fids in sorted(status.items())])

@router.post('/folders/{folder_id}/share', response_model=ApiResponse[FolderShareView])
async def create_folder_share(
    folder_id: Annotated[int, Path(gt=0)],
    body: FolderShareCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """生成/更新收藏夹分享链接（每个夹一条，改密码/有效期不会换 token）。"""
    folder = await favorite_repo.get_folder(db, folder_id, current_user.id)
    password_provided = 'password' in body.model_fields_set
    password_hash = None
    if password_provided and body.password:
        password_hash = await run_password_work(hash_password, body.password)
    expires_provided = 'expire_hours' in body.model_fields_set
    expires_at = None
    if body.expire_hours:
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=body.expire_hours)
    share = await favorite_repo.save_share(
        db, folder, current_user.id,
        password_hash=password_hash, password_provided=password_provided,
        expires_at=expires_at, expires_provided=expires_provided)
    return ApiResponse.ok(data=FolderShareView(
        token=share.token, url=f'/share/folder/{share.token}',
        password_protected=bool(share.password_hash), expires_at=share.expires_at,
    ), msg='分享链接已生成')


@router.get('/folders/{folder_id}/share', response_model=ApiResponse[FolderShareView])
async def get_folder_share(
    folder_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await favorite_repo.get_folder(db, folder_id, current_user.id)
    share = await favorite_repo.get_share_for_folder(db, folder_id, current_user.id)
    if share is None:
        raise NotFoundError('这个收藏夹还没有分享链接')
    return ApiResponse.ok(data=FolderShareView(
        token=share.token, url=f'/share/folder/{share.token}',
        password_protected=bool(share.password_hash), expires_at=share.expires_at))


@router.delete('/folders/{folder_id}/share', response_model=ApiResponse)
async def delete_folder_share(
    folder_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await favorite_repo.get_folder(db, folder_id, current_user.id)
    share = await favorite_repo.get_share_for_folder(db, folder_id, current_user.id)
    if share is not None:
        await favorite_repo.delete_share(db, share)
    return ApiResponse.ok(msg='分享链接已撤销')
