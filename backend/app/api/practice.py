"""练习 API — 开始会话、获取题目、提交答案、错题本、统计。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.exceptions import NotFoundError
from app.models.user import User
from app.schemas.common import ApiResponse, PaginatedData
from app.schemas.practice import StartPracticeRequest, SubmitAnswerRequest
from app.services.practice_service import practice_service
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


# ----------------------------------------------------------------
# Schema
# ----------------------------------------------------------------

class SessionResponse(BaseModel):
    """会话响应。"""
    id: int
    mode: str
    total_questions: int
    answered_count: int
    correct_count: int
    accuracy: float
    is_completed: bool
    started_at: str
    completed_at: str | None = None

    model_config = {"from_attributes": True}


# ----------------------------------------------------------------
# 端点
# ----------------------------------------------------------------

@router.post("/start", response_model=ApiResponse[dict])
async def start_practice(
    body: StartPracticeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """开始新的练习会话。

    Args:
        body: 练习模式和筛选条件。

    Returns:
        会话信息 + 第一道题。
    """
    session = await practice_service.start_session(
        db=db,
        user_id=current_user.id,
        mode=body.mode,
        filters=body.filters.model_dump() if body.filters is not None else None,
    )

    # 获取第一道题
    first_question = await practice_service.get_next_question(db, session)

    return ApiResponse.ok(data={
        "session": {
            "id": session.id,
            "mode": session.mode,
            "total_questions": session.total_questions,
            "answered_count": session.answered_count,
            "correct_count": session.correct_count,
            "accuracy": session.accuracy,
            "is_completed": session.is_completed,
            "skipped_count": len((session.filters or {}).get('_skipped_qids', [])),
            "started_at": session.started_at.isoformat(),
            "completed_at": session.completed_at.isoformat() if session.completed_at else None,
        },
        "current_question": first_question,
    }, msg="练习开始")


@router.get("/session/{session_id}", response_model=ApiResponse[dict])
async def get_session(
    session_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取会话详情。"""
    session = await practice_service.get_session(db, session_id)
    if not session:
        raise NotFoundError(f"会话 {session_id} 不存在")
    if session.user_id != current_user.id:
        raise NotFoundError(f"会话 {session_id} 不存在")

    await practice_service.validate_session(db, session)
    return ApiResponse.ok(data={
        "id": session.id,
        "mode": session.mode,
        "total_questions": session.total_questions,
        "answered_count": session.answered_count,
        "correct_count": session.correct_count,
        "accuracy": session.accuracy,
        "is_completed": session.is_completed,
        "started_at": session.started_at.isoformat(),
        "completed_at": session.completed_at.isoformat() if session.completed_at else None,
        "remaining": session.remaining,
        "skipped_count": len((session.filters or {}).get('_skipped_qids', [])),
    })


@router.get("/session/{session_id}/next", response_model=ApiResponse[dict])
async def get_next_question(
    session_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取下一道待答题目。"""
    session = await practice_service.get_session(db, session_id)
    if not session:
        raise NotFoundError(f"会话 {session_id} 不存在")
    if session.user_id != current_user.id:
        raise NotFoundError(f"会话 {session_id} 不存在")

    question = await practice_service.get_next_question(db, session)
    if question is None:
        return ApiResponse.ok(data={
            "completed": True,
            "session": {
                "answered_count": session.answered_count,
                "correct_count": session.correct_count,
                "total_questions": session.total_questions,
                "accuracy": session.accuracy,
                "is_completed": session.is_completed,
                "skipped_count": len((session.filters or {}).get('_skipped_qids', [])),
            },
        }, msg="练习已完成")

    return ApiResponse.ok(data={
        "completed": False,
        "current_question": question,
        "session": {
            "answered_count": session.answered_count,
            "correct_count": session.correct_count,
            "total_questions": session.total_questions,
            "accuracy": session.accuracy,
            "skipped_count": len((session.filters or {}).get('_skipped_qids', [])),
        },
    })


@router.post("/session/{session_id}/answer", response_model=ApiResponse[dict])
async def submit_answer(
    session_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    body: SubmitAnswerRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """提交答案。"""
    session = await practice_service.get_session(db, session_id)
    if not session:
        raise NotFoundError(f"会话 {session_id} 不存在")
    if session.user_id != current_user.id:
        raise NotFoundError(f"会话 {session_id} 不存在")

    result = await practice_service.submit_answer(
        db=db,
        session=session,
        question_id=body.question_id,
        user_answer=body.answer,
        time_spent_ms=body.time_spent_ms,
        submission_id=body.submission_id,
    )

    return ApiResponse.ok(data=result, msg="正确！" if result["is_correct"] else "错误，请查看解析")


@router.post("/session/{session_id}/finish", response_model=ApiResponse[dict])
async def finish_practice(
    session_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """结束当前练习并按已答题结算；未答题不计分，重复调用幂等。"""
    session = await practice_service.get_session(db, session_id)
    if not session:
        raise NotFoundError(f"会话 {session_id} 不存在")
    if session.user_id != current_user.id:
        raise NotFoundError(f"会话 {session_id} 不存在")

    progress = await practice_service.finish_session(db, session)
    return ApiResponse.ok(data=progress, msg="练习已结束")


@router.get("/sessions", response_model=ApiResponse[PaginatedData[dict]])
async def list_sessions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取练习历史列表。"""
    sessions, total = await practice_service.list_sessions(
        db=db, user_id=current_user.id, page=page, page_size=page_size
    )
    items = [
        {
            "id": s.id,
            "mode": s.mode,
            "total_questions": s.total_questions,
            "answered_count": s.answered_count,
            "correct_count": s.correct_count,
            "accuracy": s.accuracy,
            "is_completed": s.is_completed,
            "started_at": s.started_at.isoformat(),
            "completed_at": s.completed_at.isoformat() if s.completed_at else None,
        }
        for s in sessions
    ]
    return ApiResponse.ok(data=PaginatedData(
        items=items, total=total, page=page, page_size=page_size,
    ))


@router.get("/stats", response_model=ApiResponse[dict])
async def get_practice_stats(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取用户练习统计。"""
    stats = await practice_service.get_user_stats(db, current_user.id)
    return ApiResponse.ok(data=stats)
