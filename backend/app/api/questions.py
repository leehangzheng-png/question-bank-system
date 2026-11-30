"""题目管理 API — CRUD、分页搜索、批量删除。"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import ValidationError as ModelValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.database import get_db
from app.dependencies import get_admin_user, get_optional_user
from app.exceptions import NotFoundError, BadRequestError, ValidationError
from app.models.question import Question
from app.models.user import User
from app.repositories.question_repo import QuestionRepo
from app.repositories.paper_repo import PaperRepo
from app.schemas.common import ApiResponse, PaginatedData
from app.schemas.question_filter import QuestionFilter
from app.schemas.question import (
    QuestionCreate,
    QuestionUpdate,
    QuestionResponse,
    QuestionListResponse,
    QuestionBatchDelete,
)
from app.services.question_write import prepare_question_write
from app.services.question_images import validate_question_images
from app.services.embedding_service import embedding_service
from app.services.import_commit import resolve_import_targets
from app.services import difficulty_service
from app.services import image_lifecycle as assets
from app.services.question_deletion import validate_question_deletion
from app.repositories.favorite_repo import favorite_repo
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)
question_repo = QuestionRepo()
paper_repo = PaperRepo()


def _question_to_response(q: Question) -> QuestionResponse:
    """将 Question ORM 对象转为响应 Schema。"""
    return QuestionResponse(
        id=q.id,
        type=q.type,
        subject_id=q.subject_id,
        difficulty=q.difficulty,
        content=q.content,
        options=q.options,
        answer=q.confirmed_answer,
        answer_status=q.answer_status,
        answer_review_original=q.answer_review_original,
        explanation=q.explanation,
        images=q.images,
        image_revision=q.image_revision,
        created_at=q.created_at,
        updated_at=q.updated_at,
        subject_name=q.subject.name if q.subject else None,
        tags=[
            {"id": t.id, "name": t.name, "created_at": t.created_at}
            for t in (q.tags or [])
        ],
    )


def _parse_id_list(value: str | None) -> list[int] | None:
    """解析逗号分隔的 ID 字符串为列表（如 "1,3,5"）。"""
    if not value:
        return None
    try:
        ids = [int(x) for x in value.split(",") if x.strip()]
    except ValueError:
        raise BadRequestError("筛选参数格式错误，应为逗号分隔的整数")
    return ids or None


@router.get("/", response_model=ApiResponse[PaginatedData[QuestionListResponse]])
async def list_questions(
    request: Request,
    keyword: str | None = Query(default=None, description="搜索关键词"),
    type: int | None = Query(default=None, ge=1, le=5, description="题型筛选"),
    subject_id: int | None = Query(default=None, description="科目筛选"),
    difficulty: str | None = Query(default=None, description="难度筛选，支持逗号分隔多值，如 1,2"),
    tag_id: str | None = Query(default=None, description="标签筛选，支持逗号分隔多值，如 3,8"),
    favorite_folder_id: str | None = Query(default=None, description="收藏夹筛选，支持逗号分隔多值，如 1,2"),
    answer_status: str | None = Query(default=None, description="答案状态 unknown / confirmed"),
    page: int = Query(default=1, ge=1, description="页码"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    with_detail: bool = Query(default=False, description="返回完整题干与选项（组卷等需要看全题的场景）"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_user),
):
    """题目列表（分页 + 搜索 + 筛选）。

    默认只返回题干前 100 字：主列表只做扫视，把完整题干与选项塞进每一页会让响应
    变大好几倍。组卷需要逐题看全，用 with_detail=true 显式索取。
    """
    known = {'keyword', 'type', 'subject_id', 'difficulty', 'tag_id', 'favorite_folder_id',
             'answer_status', 'page', 'page_size', 'with_detail'}
    if set(request.query_params) - known:
        raise ValidationError('未知筛选参数，请检查字段名称')
    try:
        filters = QuestionFilter(keyword=keyword, type=type, subject_id=subject_id,
            difficulty=_parse_id_list(difficulty), tag_ids=_parse_id_list(tag_id),
            favorite_folder_ids=_parse_id_list(favorite_folder_id), answer_status=answer_status)
    except ModelValidationError as exc:
        raise ValidationError('筛选参数不合法，请检查关键词长度、题型/难度及科目/标签 ID') from exc
    questions, total = await question_repo.search(
        db, filters=filters, favorite_user_id=current_user.id if current_user else None,
        page=page, page_size=page_size)

    items: list[QuestionListResponse] = []
    for q in questions:
        items.append(QuestionListResponse(
            id=q.id,
            type=q.type,
            subject_id=q.subject_id,
            difficulty=q.difficulty,
            content=(q.content or "") if with_detail else (q.content[:100] if q.content else ""),
            options=list(q.options_list) if with_detail and q.options_list else None,
            images=list(q.images) if with_detail and q.images else None,
            answer=q.confirmed_answer,
            answer_status=q.answer_status,
            created_at=q.created_at,
            updated_at=q.updated_at,
            subject_name=q.subject.name if q.subject else None,
            tag_names=[t.name for t in (q.tags or [])],
        ))

    return ApiResponse.ok(data=PaginatedData(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    ))


@router.get("/{question_id}", response_model=ApiResponse[QuestionResponse])
async def get_question(question_id: int, db: AsyncSession = Depends(get_db)):
    """获取单个题目详情。"""
    question = await question_repo.get_by_id_full(db, question_id)
    if question is None:
        raise NotFoundError(f"题目不存在: id={question_id}")
    return ApiResponse.ok(data=_question_to_response(question))


@router.post("/", response_model=ApiResponse[QuestionResponse])
async def create_question(
    body: QuestionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """创建题目。"""
    await assets.fence(db)
    body = prepare_question_write(body)
    await asyncio.to_thread(validate_question_images, body)

    draft = await assets.validate_binding(db, body.images, current_user.id, None, body.image_draft_id)
    _, tags = await resolve_import_targets(db, body.subject_id, body.tag_ids)

    question = await question_repo.create(
        db,
        type=body.type,
        subject_id=body.subject_id,
        difficulty=body.difficulty,
        content=body.content,
        options=body.options,
        answer=body.answer,
        explanation=body.explanation,
        images=body.images,
        tags=tags,
        content_hash=Question.compute_hash(body.content, body.type, body.options, body.answer),
    )

    await assets.promote_new_images(db, question)
    await assets.consume(db, draft, question.images)
    await db.refresh(question, attribute_names=["subject", "tags"])
    # 新题自动判档：不阻塞保存，判完再把星级写回（后台任务自己开事务）
    difficulty_service.schedule(question.id)
    return ApiResponse.ok(data=_question_to_response(question), msg="创建成功")


@router.put("/{question_id}", response_model=ApiResponse[QuestionResponse])
async def update_question(
    question_id: int,
    body: QuestionUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """更新题目。"""
    await assets.fence(db)
    # Locking current read bypasses a MySQL snapshot begun by authentication.
    stmt = select(Question).where(Question.id == question_id).options(
        joinedload(Question.subject), joinedload(Question.tags)).with_for_update().execution_options(populate_existing=True)
    question = (await db.execute(stmt)).unique().scalar_one_or_none()
    if question is None:
        raise NotFoundError(f"题目不存在: id={question_id}")

    final = prepare_question_write(body, question)
    await asyncio.to_thread(validate_question_images, final)
    draft = await assets.validate_binding(db, final.images, current_user.id, question, body.image_draft_id)
    update_data = final.model_dump()
    update_data.pop("image_draft_id", None)
    tag_ids = update_data.pop("tag_ids")
    _, tags = await resolve_import_targets(db, final.subject_id, tag_ids)

    for key, value in update_data.items():
        setattr(question, key, value)
    question.tags = tags
    question.set_content_hash()
    question.image_revision += 1
    question.updated_at = assets.now()
    await assets.consume(db, draft, final.images)

    await db.flush()
    await db.refresh(question)
    await db.refresh(question, attribute_names=["subject", "tags"])

    embedding_service.invalidate_question(question_id)
    if 'difficulty' not in body.model_fields_set:
        # 题干/答案变了就重判；显式改过星级的题目不覆盖用户的选择
        difficulty_service.schedule(question_id)
    return ApiResponse.ok(data=_question_to_response(question), msg="更新成功")


@router.delete("/{question_id}", response_model=ApiResponse)
async def delete_question(
    question_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """删除单个题目（同时清理图片文件与试卷中的引用）。"""
    await assets.fence(db)
    question = await question_repo.get_by_id(db, question_id)
    if question is None:
        raise NotFoundError(f"题目不存在: id={question_id}")

    await validate_question_deletion(db, [question_id])
    await favorite_repo.delete_items_for_questions(db, [question_id])
    await question_repo.delete(db, question)
    await paper_repo.strip_questions(db, {question_id})
    await assets.retire_questions(db, {question_id})
    embedding_service.invalidate_question(question_id)
    return ApiResponse.ok(msg="删除成功")


@router.post("/batch-delete", response_model=ApiResponse)
async def batch_delete_questions(
    body: QuestionBatchDelete,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """批量删除题目（同时清理图片文件与试卷中的引用）。"""
    await assets.fence(db)
    await validate_question_deletion(db, body.ids)
    await favorite_repo.delete_items_for_questions(db, body.ids)
    count = await question_repo.batch_delete(db, body.ids)
    if count == 0:
        raise NotFoundError("未找到需要删除的题目")
    await paper_repo.strip_questions(db, set(body.ids))
    await assets.retire_questions(db, set(body.ids))
    for qid in body.ids:
        embedding_service.invalidate_question(qid)
    return ApiResponse.ok(msg=f"成功删除 {count} 道题目")
