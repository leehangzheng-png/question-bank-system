"""科目 Repository。"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.subject import Subject
from app.repositories.base import BaseRepository


class SubjectRepo(BaseRepository[Subject]):
    """科目数据访问。"""

    model = Subject

    async def get_tree(self, db: AsyncSession) -> list[Subject]:
        """获取科目树（按排序号排列）。"""
        result = await db.execute(
            select(Subject).order_by(Subject.parent_id, Subject.sort, Subject.id)
        )
        return list(result.scalars().all())

    async def get_ordered(self, db: AsyncSession) -> list[Subject]:
        """获取排序后的平铺列表。"""
        result = await db.execute(select(Subject).order_by(Subject.sort, Subject.id))
        return list(result.scalars().all())

    async def get_by_name(
        self, db: AsyncSession, name: str, exclude_id: int | None = None
    ) -> Subject | None:
        """按名称查重。"""
        stmt = select(Subject).where(Subject.name == name)
        if exclude_id is not None:
            stmt = stmt.where(Subject.id != exclude_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def reparent_children(self, db: AsyncSession, parent_id: int) -> None:
        """将指定父科目的所有子科目 parent_id 置空。"""
        await db.execute(
            update(Subject)
            .where(Subject.parent_id == parent_id)
            .values(parent_id=None)
        )
