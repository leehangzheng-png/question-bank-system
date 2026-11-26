"""Manual wrong-book operations."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import NotFoundError
from app.models.question import Question
from app.repositories.wrong_book_repo import wrong_book_repo


class WrongBookService:
    async def add(self, db: AsyncSession, user_id: int, question_id: int):
        question = await db.get(Question, question_id)
        if question is None:
            raise NotFoundError(f"题目不存在: id={question_id}")
        return await wrong_book_repo.add(db, user_id, question_id)

    async def remove(self, db: AsyncSession, user_id: int, question_id: int) -> bool:
        return await wrong_book_repo.remove(db, user_id, question_id)

    async def page(self, db: AsyncSession, user_id: int, page: int, page_size: int):
        return await wrong_book_repo.page_for_user(db, user_id, page, page_size)

    async def count(self, db: AsyncSession, user_id: int) -> int:
        return await wrong_book_repo.count_for_user(db, user_id)


wrong_book_service = WrongBookService()
