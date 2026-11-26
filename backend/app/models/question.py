"""题目 ORM 模型。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    DateTime,
    ForeignKey,
    JSON,
    event,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    """返回当前 UTC 时间（替代已弃用的 datetime.utcnow）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Question(Base):
    """题目表。

    题型 type: 1=单选, 2=多选, 3=判断, 4=填空, 5=简答。
    难度 difficulty: 1=容易, 2=较易, 3=中等, 4=较难, 5=困难。
    options / answer / images 使用 JSON 类型存储。
    内容中的图片用 {{img:N}} 占位符，N 对应 images 数组下标。

    Attributes:
        id: 主键。
        type: 题型 (1-5)。
        subject_id: 所属科目 ID。
        difficulty: 难度等级 (1-5)。
        content: 题目内容（支持 {{img:N}} 占位符）。
        options: 选项列表 (JSON)。
        answer: 答案 (JSON)。
        explanation: 答案解析。
        images: 图片路径列表 (JSON)。
        content_hash: 内容哈希 (SHA256)，用于 O(1) 去重。
        created_at: 创建时间。
        updated_at: 最后更新时间。
    """

    __tablename__ = "questions"
    __table_args__ = (
        Index("idx_questions_type", "type"),
        Index("idx_questions_subject_id", "subject_id"),
        Index("idx_questions_difficulty", "difficulty"),
        Index("idx_questions_updated_at", "updated_at"),
        Index("idx_questions_type_diff", "type", "difficulty"),
        Index("idx_questions_answer_status", "answer_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1=单选 2=多选 3=判断 4=填空 5=简答"
    )
    subject_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("subjects.id", ondelete="RESTRICT"), nullable=False
    )
    difficulty: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=3, comment="1-5 难度"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list | None] = mapped_column(JSON, default=None)
    answer: Mapped[Any] = mapped_column(JSON, nullable=False)
    answer_status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="unknown")
    answer_review_original: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    explanation: Mapped[str | None] = mapped_column(Text, default=None)
    image_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    images: Mapped[list | None] = mapped_column(JSON, default=None)
    content_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, default=None, index=True,
        comment="SHA256 哈希用于去重"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
    )

    # 关联关系
    subject: Mapped["Subject"] = relationship("Subject", back_populates="questions")
    tags: Mapped[list["Tag"]] = relationship(
        "Tag",
        secondary="question_tags",
        back_populates="questions",
        lazy="selectin",
    )

    # 图片占位符常量
    IMG_PLACEHOLDER_PREFIX: str = "{{img:"
    IMG_PLACEHOLDER_SUFFIX: str = "}}"

    @staticmethod
    def compute_hash(content: str, qtype: int, options: Any, answer: Any) -> str:
        """计算题目内容的 SHA256 哈希（用于去重）。"""
        from app.services.question_fingerprint import raw_question_hash
        return raw_question_hash(content, qtype, options, answer)

    def set_content_hash(self) -> None:
        """计算并设置 content_hash。"""
        self.content_hash = self.compute_hash(
            self.content, self.type, self.options, self.answer
        )

    @property
    def options_list(self) -> list[str]:
        """将 JSON options 转为字符串列表。"""
        if self.options is None:
            return []
        if isinstance(self.options, list):
            return self.options
        return json.loads(self.options) if isinstance(self.options, str) else []

    def get_answer_display(self) -> str:
        """获取答案的可显示文本。"""
        if not self.has_confirmed_answer:
            return "答案未知（待补全）"
        answer = self.confirmed_answer
        if isinstance(answer, bool):
            return '正确' if answer else '错误'
        if isinstance(answer, str):
            try:
                answer = json.loads(answer)
            except (json.JSONDecodeError, TypeError):
                return answer
        if isinstance(answer, list):
            return ", ".join(str(a) for a in answer)
        return str(answer) if answer is not None else ""

    def __repr__(self) -> str:
        content_preview = self.content[:30] if self.content else ""
        return f"<Question(id={self.id}, type={self.type}, content='{content_preview}...')>"

    @property
    def has_confirmed_answer(self) -> bool:
        from app.services.answer_format import answer_status_for_value
        return self.answer_status == 'confirmed' and answer_status_for_value(
            self.answer, self.type, self.options) == 'confirmed'

    @property
    def confirmed_answer(self) -> Any:
        """Canonical read contract, including accepted historical formats."""
        from app.services.answer_format import normalize_and_validate_answer_for_write
        return normalize_and_validate_answer_for_write(self.answer, self.type, self.options) if self.has_confirmed_answer else None


@event.listens_for(Question, 'before_insert')
@event.listens_for(Question, 'before_update')
def _persist_answer_status(mapper, connection, question: Question) -> None:
    """One guard for normal CRUD, imports, and other ORM write paths."""
    from app.services.answer_format import answer_status_for_value
    state = inspect(question)
    changed = state.pending or any(state.attrs[name].history.has_changes()
        for name in ('answer', 'type', 'options'))
    if not changed:
        return
    question.answer_status = answer_status_for_value(question.answer, question.type, question.options)
    if question.answer_status == 'unknown':
        if question.answer is not None:
            question.answer_review_original = question.answer
        question.answer = None
