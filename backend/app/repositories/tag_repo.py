"""标签 Repository。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tag import Tag
from app.repositories.base import BaseRepository


class TagRepo(BaseRepository[Tag]):
    """标签数据访问。"""

    model = Tag

    async def get_all_ordered(self, db: AsyncSession) -> list[Tag]:
        """获取全部标签（按创建时间倒序）。"""
        result = await db.execute(
            select(Tag).order_by(Tag.created_at.desc(), Tag.id.desc())
        )
        return list(result.scalars().all())

    async def get_by_name(self, db: AsyncSession, name: str) -> Tag | None:
        """按名称精确查找。"""
        result = await db.execute(select(Tag).where(Tag.name == name))
        return result.scalar_one_or_none()

    async def name_exists(
        self, db: AsyncSession, name: str, exclude_id: int | None = None
    ) -> bool:
        """检查标签名是否已存在（可选排除指定 ID）。"""
        stmt = select(Tag.id).where(Tag.name == name)
        if exclude_id is not None:
            stmt = stmt.where(Tag.id != exclude_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def get_by_ids(
        self, db: AsyncSession, ids: list[int]
    ) -> list[Tag]:
        """批量按 ID 查询。"""
        result = await db.execute(select(Tag).where(Tag.id.in_(ids)))
        return list(result.scalars().all())
