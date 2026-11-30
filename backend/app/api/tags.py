"""标签管理 API — CRUD 操作。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_admin_user
from app.exceptions import NotFoundError, ConflictError
from app.models.user import User
from app.repositories.tag_repo import TagRepo
from app.schemas.common import ApiResponse
from app.schemas.tag import TagCreate, TagMergeRequest, TagUpdate, TagResponse
from app.services.cache_service import cache, CACHE_TAG_LIST
from app.services import tag_governance
from app.services.tag_cache import tag_cache
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)
tag_repo = TagRepo()


@router.get("/", response_model=ApiResponse[list[TagResponse]])
async def list_tags(db: AsyncSession = Depends(get_db)):
    """获取所有标签（按创建时间倒序，带 TTL 缓存，写操作时失效）。"""
    cached = cache.get(CACHE_TAG_LIST)
    if cached is not None:
        return ApiResponse.ok(data=cached)

    generation = tag_cache.generation
    tags = await tag_repo.get_all_ordered(db)
    data = list(tags)
    if generation == tag_cache.generation:
        cache.set(CACHE_TAG_LIST, data, ttl_seconds=60)
    return ApiResponse.ok(data=data)


# ------------------------------------------------------------------
# 标签治理：疑似重复、合并、撤销
# 注意路由顺序：这些字面量路径必须排在 /{tag_id} 之前，否则 "merges" 会被当成 id
# ------------------------------------------------------------------

@router.get("/merge-candidates", response_model=ApiResponse[list[dict]])
async def list_merge_candidates(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """列出「疑似同一个标签」的候选（归一化同名 + 同族高度相似），带各自题数。

    只给证据、不自动合并：合并会静默改掉题目上的标签，必须由人确认。
    """
    tags = await tag_governance.usages(db)
    candidates = await asyncio.to_thread(tag_governance.find_candidates, tags)
    return ApiResponse.ok(data=[candidate.as_dict() for candidate in candidates])


@router.get("/merges", response_model=ApiResponse[list[dict]])
async def list_tag_merges(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """按时间、ID 倒序分页读取合并记录，保留旧列表响应。

    客户端可多取一条判断是否有下一页（例如 limit=21，每页显示 20 条）。
    """
    return ApiResponse.ok(data=await tag_governance.recent_merges(db, limit, offset))


@router.post("/merge", response_model=ApiResponse[dict])
async def merge_tags(
    body: TagMergeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """把 source 标签的题目并到 target，然后删掉 source（写台账，可撤销）。"""
    result = await tag_governance.merge(db, body.source_id, body.target_id, current_user.id)
    tag_cache.changed(db)
    return ApiResponse.ok(data=result, msg=f"已合并 {result['moved']} 道题的标签")


@router.post("/merges/{log_id}/undo", response_model=ApiResponse[dict])
async def undo_tag_merge(
    log_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """撤销一次合并：重建被合并掉的标签，并把当时搬走的题号挂回去。"""
    result = await tag_governance.undo(db, log_id)
    tag_cache.changed(db)
    msg = f"已恢复标签「{result['name']}」"
    if result['log']['restore_scope'] == 'recorded_only':
        msg += '；历史恢复信息不完整，仅恢复已记录且仍存在的题目'
    return ApiResponse.ok(data=result, msg=msg)


@router.get("/{tag_id}", response_model=ApiResponse[TagResponse])
async def get_tag(tag_id: int, db: AsyncSession = Depends(get_db)):
    """获取单个标签详情。"""
    tag = await tag_repo.get_by_id(db, tag_id)
    if tag is None:
        raise NotFoundError(f"标签不存在: id={tag_id}")
    return ApiResponse.ok(data=TagResponse.model_validate(tag))


@router.post("/", response_model=ApiResponse[TagResponse])
async def create_tag(
    body: TagCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """创建标签。"""
    if await tag_repo.name_exists(db, body.name):
        raise ConflictError(f"标签名称已存在: {body.name}")

    try:
        tag = await tag_repo.create(db, name=body.name)
    except IntegrityError:
        await db.rollback()
        raise ConflictError(f"标签名称已存在: {body.name}")
    tag_cache.changed(db)
    return ApiResponse.ok(data=TagResponse.model_validate(tag), msg="创建成功")


@router.put("/{tag_id}", response_model=ApiResponse[TagResponse])
async def update_tag(
    tag_id: int,
    body: TagUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """更新标签名称。"""
    tag = await tag_repo.get_by_id(db, tag_id)
    if tag is None:
        raise NotFoundError(f"标签不存在: id={tag_id}")

    if await tag_repo.name_exists(db, body.name, exclude_id=tag_id):
        raise ConflictError(f"标签名称已存在: {body.name}")

    tag.name = body.name
    try:
        await db.flush()
        await db.refresh(tag)
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(f"标签名称已存在: {body.name}") from exc
    tag_cache.changed(db)
    return ApiResponse.ok(data=TagResponse.model_validate(tag), msg="更新成功")


@router.delete("/{tag_id}", response_model=ApiResponse)
async def delete_tag(
    tag_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """删除标签（同时清除关联关系）。"""
    tag = await tag_repo.get_by_id(db, tag_id)
    if tag is None:
        raise NotFoundError(f"标签不存在: id={tag_id}")

    await tag_repo.delete(db, tag)
    tag_cache.changed(db)
    return ApiResponse.ok(msg="删除成功")
