"""Manually collected wrong-book items (one row per user/question)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class WrongBookItem(Base):
    """A question the user explicitly added to their wrong book.

    There is deliberately no automatic writer: practice answer records and this
    table are independent, so removing an item never rewrites practice history.
    """

    __tablename__ = "wrong_book_items"
    __table_args__ = (
        UniqueConstraint("user_id", "question_id", name="uq_wrong_book_user_question"),
        Index("ix_wrong_book_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("questions.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
