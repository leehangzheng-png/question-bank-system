"""试卷 ORM 模型。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    JSON,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Paper(Base):
    """试卷表。

    question_ids_order 使用 JSON 类型，格式为:
        [{"qid": 1, "score": 5}, {"qid": 3, "score": 10}, ...]
    同时保存题目顺序和每题配分。

    Attributes:
        id: 主键。
        user_id: 所属用户 ID。
        title: 试卷标题。
        description: 试卷描述（可选）。
        question_ids_order: 题目顺序和配分 (JSON)。
        total_score: 总分（冗余存储，由 question_ids_order 计算）。
        time_limit_minutes: 考试时间（分钟），NULL 表示不限时。
        created_at: 创建时间。
        updated_at: 最后更新时间。
    """

    __tablename__ = "papers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, default=None)
    question_ids_order: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list,
        comment="[{\"qid\":1,\"score\":5},...] 题目顺序和配分"
    )
    total_score: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0
    )
    time_limit_minutes: Mapped[int | None] = mapped_column(
        SmallInteger, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow
    )

    # 关联
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    user: Mapped["User"] = relationship("User", back_populates="papers", lazy="raise")

    @property
    def question_count(self) -> int:
        """试卷中的题目数量。"""
        return len(self.question_ids_order) if self.question_ids_order else 0

    def compute_total_score(self) -> float:
        """根据 question_ids_order 计算总分。"""
        if not self.question_ids_order:
            return 0.0
        return sum(item.get("score", 0) for item in self.question_ids_order)

    def get_qids(self) -> list[int]:
        """获取所有题目 ID（保持顺序）。"""
        if not self.question_ids_order:
            return []
        return [item["qid"] for item in self.question_ids_order]

    def __repr__(self) -> str:
        return f"<Paper(id={self.id}, title='{self.title}', count={self.question_count})>"
