"""科目 ORM 模型 — 支持自引用树形结构。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import ForeignKey, Integer, String, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Subject(Base):
    """科目表。

    通过 parent_id 自引用实现树形层级，写入由科目服务校验父链和深度。
    使用 sort 字段控制同级排序顺序。

    Attributes:
        id: 主键。
        name: 科目名称。
        parent_id: 父科目 ID，NULL 表示根节点。
        sort: 同级排序序号。
        created_at: 创建时间。
    """

    __tablename__ = "subjects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("subjects.id", ondelete="SET NULL"), default=None
    )
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    # 自引用关系
    parent: Mapped[Subject | None] = relationship(
        "Subject", remote_side="Subject.id", back_populates="children"
    )
    children: Mapped[list[Subject]] = relationship(
        "Subject", back_populates="parent", order_by="Subject.sort"
    )

    # 关联题目
    questions: Mapped[list["Question"]] = relationship(
        "Question", back_populates="subject", lazy="selectin"
    )

    def __repr__(self) -> str:
        return f"<Subject(id={self.id}, name='{self.name}', parent_id={self.parent_id})>"
