"""Manual wrong-book API."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.exceptions import NotFoundError
from app.models.user import User
from app.schemas.common import ApiResponse, PaginatedData
from app.schemas.wrong_book import WrongBookAddResult, WrongBookItemView
from app.services.wrong_book_service import wrong_book_service
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


def _view(item, question, subject_name) -> WrongBookItemView:
    return WrongBookItemView(
        id=item.id,
        question_id=item.question_id,
        content=question.content or "",
        options=list(question.options_list) if question.options_list else None,
        images=list(question.images) if question.images else None,
        type=question.type,
        difficulty=question.difficulty,
        subject_id=question.subject_id,
        subject_name=subject_name,
        answer=question.confirmed_answer,
        explanation=question.explanation,
        collected_at=item.created_at,
    )


@router.get("", response_model=ApiResponse[PaginatedData[WrongBookItemView]])
async def list_wrong_book(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows, total = await wrong_book_service.page(db, current_user.id, page, page_size)
    items = [_view(item, question, subject_name) for item, question, subject_name in rows]
    return ApiResponse.ok(data=PaginatedData(
        items=items, total=total, page=page, page_size=page_size,
    ))


@router.post("/{question_id}", response_model=ApiResponse[WrongBookAddResult])
async def add_wrong_book_item(
    question_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _item, created = await wrong_book_service.add(db, current_user.id, question_id)
    return ApiResponse.ok(
        data=WrongBookAddResult(question_id=question_id, created=created),
        msg="已加入错题本" if created else "已在错题本中",
    )


@router.delete("/{question_id}", response_model=ApiResponse)
async def remove_wrong_book_item(
    question_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    removed = await wrong_book_service.remove(db, current_user.id, question_id)
    if not removed:
        raise NotFoundError("错题本中没有这道题")
    return ApiResponse.ok(msg="已从错题本移除")
