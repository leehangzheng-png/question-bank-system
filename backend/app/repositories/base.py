"""BaseRepository — 泛型 CRUD 基类。

所有实体 Repository 继承此类，获得统一的数据访问方法。
"""

from __future__ import annotations

from typing import Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

ModelT = TypeVar("ModelT")


class BaseRepository(Generic[ModelT]):
    """泛型 Repository 基类。

    用法:
        class SubjectRepo(BaseRepository[Subject]):
            model = Subject

        repo = SubjectRepo()
        subject = await repo.get_by_id(db, 1)
    """

    model: type[ModelT]

    # ------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------

    async def get_by_id(self, db: AsyncSession, id: int) -> ModelT | None:
        """按主键查询。"""
        result = await db.execute(select(self.model).where(self.model.id == id))
        return result.scalar_one_or_none()

    async def get_all(self, db: AsyncSession) -> list[ModelT]:
        """查询全部记录。"""
        result = await db.execute(select(self.model))
        return list(result.scalars().all())

    async def exists(self, db: AsyncSession, id: int) -> bool:
        """检查记录是否存在。"""
        result = await db.execute(select(self.model.id).where(self.model.id == id))
        return result.scalar_one_or_none() is not None

    # ------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------

    async def create(
        self, db: AsyncSession, flush: bool = True, **kwargs
    ) -> ModelT:
        """创建新记录。

        Args:
            db: 数据库会话。
            flush: 是否立即 flush（默认 True，可获取自增 ID）。
            **kwargs: 模型字段。

        Returns:
            新建的 ORM 实例（已 flush，可访问自增 ID）。
        """
        instance = self.model(**kwargs)
        db.add(instance)
        if flush:
            await db.flush()
            await db.refresh(instance)
        return instance

    async def delete(self, db: AsyncSession, instance: ModelT) -> None:
        """删除记录。"""
        await db.delete(instance)
        await db.flush()
