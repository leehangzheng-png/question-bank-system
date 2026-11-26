"""题目-标签关联表 ORM 模型。

多对多关联中间表，联合主键 (question_id, tag_id)。
"""

from __future__ import annotations

from sqlalchemy import Integer, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionTag(Base):
    """题目-标签关联表。

    Attributes:
        question_id: 题目 ID（联合主键）。
        tag_id: 标签 ID（联合主键）。
    """

    __tablename__ = "question_tags"

    question_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("questions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tags.id", ondelete="CASCADE"),
        primary_key=True,
    )

    def __repr__(self) -> str:
        return f"<QuestionTag(qid={self.question_id}, tid={self.tag_id})>"
