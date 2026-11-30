"""科目管理 API — 支持树形结构 CRUD 与拖拽排序。"""

from __future__ import annotations

from typing import Annotated
from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_admin_user
from app.exceptions import NotFoundError
from app.models.subject import Subject
from app.models.user import User
from app.repositories.subject_repo import SubjectRepo
from app.schemas.common import ApiResponse
from app.schemas.subject import (
    SubjectCreate,
    SubjectUpdate,
    SubjectResponse,
    SubjectTreeNode,
)
from sqlalchemy import select, func

from app.models.question import Question
from app.services.cache_service import cache, CACHE_SUBJECT_TREE
from app.services.subject_service import subject_service, validate_hierarchy
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)
subject_repo = SubjectRepo()


def _build_subject_tree(
    subjects: list[Subject],
    question_counts: dict[int, int] | None = None,
) -> list[SubjectTreeNode]:
    """将平铺的科目列表构建为树形结构（附带每科目题目数）。"""
    node_map: dict[int, SubjectTreeNode] = {}
    roots: list[SubjectTreeNode] = []
    question_counts = question_counts or {}

    validate_hierarchy({s.id: s.parent_id for s in subjects}, historical=True)
    for s in sorted(subjects, key=lambda x: (x.sort, x.id)):
        node = SubjectTreeNode(
            id=s.id,
            name=s.name,
            parent_id=s.parent_id,
            sort=s.sort,
            created_at=s.created_at,
            question_count=question_counts.get(s.id, 0),
            children=[],
        )
        node_map[s.id] = node

    for node in node_map.values():
        if node.parent_id is not None and node.parent_id in node_map:
            node_map[node.parent_id].children.append(node)
        else:
            roots.append(node)

    return roots


@router.get("/tree", response_model=ApiResponse[list[SubjectTreeNode]])
async def get_subject_tree(db: AsyncSession = Depends(get_db)):
    """获取科目树（带 TTL 缓存，写操作时主动失效）。"""
    cached = cache.get(CACHE_SUBJECT_TREE)
    if cached is not None:
        return ApiResponse.ok(data=cached)

    generation = subject_service.cache_generation
    subjects = await subject_repo.get_tree(db)
    # Direct counts: question writes invalidate on flush and root commit.
    count_result = await db.execute(
        select(Question.subject_id, func.count(Question.id))
        .group_by(Question.subject_id)
    )
    counts = {row[0]: row[1] for row in count_result.all()}
    tree = _build_subject_tree(subjects, counts)
    if generation == subject_service.cache_generation:
        cache.set(CACHE_SUBJECT_TREE, tree, ttl_seconds=60)
    return ApiResponse.ok(data=tree)


@router.get("/", response_model=ApiResponse[list[SubjectResponse]])
async def list_subjects(db: AsyncSession = Depends(get_db)):
    """获取所有科目（平铺列表）。"""
    subjects = await subject_repo.get_ordered(db)
    return ApiResponse.ok(data=list(subjects))


@router.get("/{subject_id}", response_model=ApiResponse[SubjectResponse])
async def get_subject(subject_id: Annotated[int, Path(gt=0, le=9223372036854775807)], db: AsyncSession = Depends(get_db)):
    """获取单个科目详情。"""
    subject = await subject_repo.get_by_id(db, subject_id)
    if subject is None:
        raise NotFoundError(f"科目不存在: id={subject_id}")
    return ApiResponse.ok(data=SubjectResponse.model_validate(subject))


@router.post("/", response_model=ApiResponse[SubjectResponse])
async def create_subject(
    body: SubjectCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """创建科目。"""
    subject = await subject_service.create(db, body)
    return ApiResponse.ok(data=SubjectResponse.model_validate(subject), msg="创建成功")


@router.put("/{subject_id}", response_model=ApiResponse[SubjectResponse])
async def update_subject(
    subject_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    body: SubjectUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """更新科目。"""
    subject = await subject_service.update(db, subject_id, body)
    return ApiResponse.ok(data=SubjectResponse.model_validate(subject), msg="更新成功")


@router.delete("/{subject_id}", response_model=ApiResponse)
async def delete_subject(
    subject_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """有直属题目则409；否则删除科目并将子科目提升为根，保留题目。"""
    await subject_service.delete(db, subject_id)
    return ApiResponse.ok(msg="删除成功")


@router.put("/{subject_id}/move", response_model=ApiResponse[SubjectResponse])
async def move_subject(
    subject_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    parent_id: Annotated[int | None, Query(gt=0, le=9223372036854775807)] = None,
    sort: Annotated[int, Query(ge=-2147483648, le=2147483647)] = 0,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """拖拽排序/移动科目。"""
    subject = await subject_service.update(db, subject_id, SubjectUpdate(parent_id=parent_id, sort=sort))
    return ApiResponse.ok(data=SubjectResponse.model_validate(subject), msg="移动成功")
