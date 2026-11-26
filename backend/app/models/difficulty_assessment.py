"""题目难度判档记录（认知负荷判档法 v2.4）。

每题一行，保存 B/C/D/E 维度分、总分、知识点保底、最终档位与星级、判档依据，
以及判档当时的题干摘要（源变化后可以判断是否已经过期）。questions.difficulty 仍是
展示用的 1–5 星，判档表是"为什么是这个星"的可复核依据。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DifficultyAssessment(Base):
    __tablename__ = 'question_difficulty_assessments'
    __table_args__ = (
        Index('ix_difficulty_level', 'level'),
        Index('ix_difficulty_method', 'method'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey('questions.id', ondelete='CASCADE'), nullable=False, unique=True)
    method: Mapped[str] = mapped_column(String(32), nullable=False, default='cognitive_load_v2.4')
    # 维度分与总分（被跳过的题留空）
    b: Mapped[int | None] = mapped_column(Integer, nullable=True)
    c: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    e: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    knowledge_points: Mapped[int | None] = mapped_column(Integer, nullable=True)
    k_floor: Mapped[str | None] = mapped_column(String(2), nullable=True)
    level: Mapped[str | None] = mapped_column(String(8), nullable=True)
    stars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    basis: Mapped[str | None] = mapped_column(Text, nullable=True)
    skipped: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 判档前的难度（回滚与"改了多少"都靠它）
    old_difficulty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    def __repr__(self) -> str:
        return (f"<DifficultyAssessment(qid={self.question_id}, level='{self.level}', "
                f"stars={self.stars})>")
