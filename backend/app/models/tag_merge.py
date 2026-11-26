"""标签合并台账：谁并到谁、动了哪些题、能不能撤销。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class TagMergeLog(Base):
    """一次「把 source 合并进 target」的记录。

    撤销靠 `source_question_ids`：合并前 source 标签上的**全部**题号都要记下来（含与
    目标重叠、无需搬动的那些），撤销就是重建 source 标签并把这些题号挂回去。
    `question_ids` 只记实际搬走的差集，用于核对搬了多少、搬了哪些；只按差集撤销会把
    「原来同时挂两个标签」的题丢掉 source 侧的关系。
    目标标签保留原名，不做别名重定向——撤销是显式的。
    """

    __tablename__ = 'tag_merge_logs'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_tag_id: Mapped[int] = mapped_column(Integer, nullable=False)
    source_name: Mapped[str] = mapped_column(String(50), nullable=False)
    target_tag_id: Mapped[int] = mapped_column(Integer, nullable=False)
    target_name: Mapped[str] = mapped_column(String(50), nullable=False)
    question_ids: Mapped[str] = mapped_column(Text, nullable=False, default='[]')
    #: 合并前 source 的完整题号；撤销按它恢复（列加入前的历史台账保持 '[]'，只能按差集恢复）
    source_question_ids: Mapped[str] = mapped_column(Text, nullable=False, default='[]')
    moved_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    undone_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
