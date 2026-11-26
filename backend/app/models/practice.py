"""练习会话 ORM 模型。

PracticeSession: 一次练习会话（随机抽题 / 顺序刷题 / 错题重做）
PracticeAnswer: 单道题的作答记录（含正误、用时）
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Integer, String, DateTime, Boolean, Float, JSON, ForeignKey, Text, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class PracticeSession(Base):
    """练习会话表。

    记录一次练习的元数据：模式、筛选条件、进度、正确率。
    """

    __tablename__ = "practice_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="random",
        comment="random / sequential / wrong_book"
    )
    filters: Mapped[dict | None] = mapped_column(
        JSON, nullable=True,
        comment="筛选条件: {subject_id, type, difficulty, tag_ids, count}"
    )
    total_questions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="题目总数"
    )
    answered_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="已答题数"
    )
    correct_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="正确题数"
    )
    is_completed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True,
    )

    # 关联
    answers: Mapped[list["PracticeAnswer"]] = relationship(
        "PracticeAnswer", back_populates="session", lazy="selectin",
        cascade="all, delete-orphan",
    )

    @property
    def accuracy(self) -> float:
        """正确率（0-100）。"""
        if self.answered_count == 0:
            return 0.0
        return round(self.correct_count / self.answered_count * 100, 1)

    @property
    def remaining(self) -> int:
        """剩余题目数。"""
        return max(0, self.total_questions - self.answered_count)

    def __repr__(self) -> str:
        return (
            f"<PracticeSession(id={self.id}, mode='{self.mode}', "
            f"answered={self.answered_count}/{self.total_questions}, "
            f"accuracy={self.accuracy}%)>"
        )


class PracticeAnswer(Base):
    """练习作答记录表。

    记录每道题的作答详情：用户答案、是否正确、用时。
    """

    __tablename__ = "practice_answers"
    __table_args__ = (
        Index('uq_practice_answer_session_question', 'session_id', 'question_id', unique=True),
        Index('uq_practice_answer_session_submission', 'session_id', 'submission_id', unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("practice_sessions.id"), nullable=False, index=True
    )
    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("questions.id"), nullable=False
    )
    user_answer: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="用户答案（JSON序列化）"
    )
    submission_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    submission_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_correct: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    time_spent_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="作答耗时（毫秒）"
    )
    answered_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    # 关联
    session: Mapped["PracticeSession"] = relationship(
        "PracticeSession", back_populates="answers",
    )

    def __repr__(self) -> str:
        return (
            f"<PracticeAnswer(id={self.id}, qid={self.question_id}, "
            f"correct={self.is_correct}, time={self.time_spent_ms}ms)>"
        )
