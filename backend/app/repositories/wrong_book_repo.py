"""Persistence for manually collected wrong-book items."""
from __future__ import annotations

from sqlalchemy import func, select, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.question import Question
from app.models.subject import Subject
from app.models.wrong_book import WrongBookItem


class WrongBookRepo:
    async def find(self, db: AsyncSession, user_id: int, question_id: int) -> WrongBookItem | None:
        return (await db.execute(select(WrongBookItem).where(
            WrongBookItem.user_id == user_id,
            WrongBookItem.question_id == question_id,
        ).with_for_update())).scalar_one_or_none()

    async def add(self, db: AsyncSession, user_id: int, question_id: int) -> tuple[WrongBookItem, bool]:
        existing = await self.find(db, user_id, question_id)
        if existing is not None:
            return existing, False
        item = WrongBookItem(user_id=user_id, question_id=question_id)
        db.add(item)
        try:
            await db.flush()
        except IntegrityError:
            # A concurrent add won the unique key. Keep the endpoint idempotent
            # without leaving a failed flush in the request transaction.
            await db.rollback()
            existing = await self.find(db, user_id, question_id)
            if existing is None:
                raise
            return existing, False
        return item, True

    async def remove(self, db: AsyncSession, user_id: int, question_id: int) -> bool:
        result = await db.execute(delete(WrongBookItem).where(
            WrongBookItem.user_id == user_id,
            WrongBookItem.question_id == question_id,
        ))
        return bool(result.rowcount)

    async def count_for_user(self, db: AsyncSession, user_id: int) -> int:
        return int(await db.scalar(select(func.count(WrongBookItem.id)).where(
            WrongBookItem.user_id == user_id)) or 0)

    async def page_for_user(self, db: AsyncSession, user_id: int, page: int, page_size: int):
        total = await self.count_for_user(db, user_id)
        rows = (await db.execute(
            select(WrongBookItem, Question, Subject.name)
            .join(Question, Question.id == WrongBookItem.question_id)
            .outerjoin(Subject, Subject.id == Question.subject_id)
            .where(WrongBookItem.user_id == user_id)
            .order_by(WrongBookItem.created_at.desc(), WrongBookItem.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )).all()
        return rows, total


wrong_book_repo = WrongBookRepo()
