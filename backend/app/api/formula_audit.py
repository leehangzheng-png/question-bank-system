"""公式体检 API：一次扫描（按科目/题型缓存），分页返回问题条目。"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_admin_user
from app.models.question import Question
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services import formula_audit
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


@router.get("/", response_model=ApiResponse[dict])
async def audit_formulas(
    subject_id: int | None = Query(default=None, gt=0),
    type: int | None = Query(default=None, ge=1, le=5, description="题型 1-5"),
    kind: str | None = Query(default=None, description="只看某类问题：unclosed/empty/braces/glued/delimiter"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_admin_user),
):
    """扫描题目里的公式字段，列出「页面上会显示成原文」的位置。

    只读；按「科目 + 题型」缓存 120 秒，翻页与按类型筛选不重复扫描全库。
    """
    if kind is not None and kind not in formula_audit.ISSUE_LABELS:
        kind = None
    key = (subject_id, type)
    result = formula_audit.cached(key)
    if result is None:
        stmt = select(Question.id, Question.content, Question.options,
                      Question.explanation, Question.answer)
        if subject_id is not None:
            stmt = stmt.where(Question.subject_id == subject_id)
        if type is not None:
            stmt = stmt.where(Question.type == type)
        rows = (await db.execute(stmt.order_by(Question.id))).all()
        result = formula_audit.audit_questions(rows)
        formula_audit.remember(key, result)
    issues = result.issues if kind is None else [issue for issue in result.issues if issue.kind == kind]
    start = (page - 1) * page_size
    return ApiResponse.ok(data={
        'summary': result.summary(),
        'items': [asdict(issue) for issue in issues[start:start + page_size]],
        'total': len(issues),
        'page': page,
        'page_size': page_size,
        'kind': kind,
    })
