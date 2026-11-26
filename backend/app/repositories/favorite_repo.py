"""收藏夹数据访问：所有查询都带 user_id，避免跨用户可见。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ConflictError, NotFoundError
from app.models.favorite import FavoriteFolder, FavoriteFolderShare, FavoriteItem
from app.models.question import Question
from app.models.subject import Subject

DEFAULT_FOLDER_NAME = '默认收藏'


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class FavoriteRepo:
    async def list_folders(self, db: AsyncSession, user_id: int) -> list[tuple[FavoriteFolder, int]]:
        counts = (select(FavoriteItem.folder_id, func.count(FavoriteItem.id).label('items_count'))
                  .group_by(FavoriteItem.folder_id).subquery())
        rows = await db.execute(
            select(FavoriteFolder, func.coalesce(counts.c.items_count, 0))
            .outerjoin(counts, counts.c.folder_id == FavoriteFolder.id)
            .where(FavoriteFolder.user_id == user_id)
            .order_by(FavoriteFolder.sort.asc(), FavoriteFolder.id.asc()))
        return [(folder, int(count)) for folder, count in rows.all()]

    async def ensure_default_folder(self, db: AsyncSession, user_id: int) -> FavoriteFolder:
        folder = await db.scalar(select(FavoriteFolder).where(
            FavoriteFolder.user_id == user_id, FavoriteFolder.name == DEFAULT_FOLDER_NAME))
        if folder is not None:
            return folder
        folder = FavoriteFolder(user_id=user_id, name=DEFAULT_FOLDER_NAME, sort=0)
        db.add(folder)
        await db.flush()
        return folder

    async def get_folder(self, db: AsyncSession, folder_id: int, user_id: int) -> FavoriteFolder:
        folder = await db.scalar(select(FavoriteFolder).where(
            FavoriteFolder.id == folder_id, FavoriteFolder.user_id == user_id))
        if folder is None:
            raise NotFoundError('收藏夹不存在')
        return folder

    async def next_folder_sort(self, db: AsyncSession, user_id: int) -> int:
        current = await db.scalar(select(func.max(FavoriteFolder.sort)).where(FavoriteFolder.user_id == user_id))
        return int(current or 0) + 1

    async def create_folder(self, db: AsyncSession, user_id: int, name: str, note: str | None) -> FavoriteFolder:
        name = name.strip()
        if not name:
            raise ConflictError('收藏夹名称不能为空')
        # 先查重再插入：常见的重名走业务错误，不触发整段事务回滚
        duplicate = await db.scalar(select(FavoriteFolder.id).where(
            FavoriteFolder.user_id == user_id, FavoriteFolder.name == name))
        if duplicate is not None:
            raise ConflictError('同名收藏夹已存在')
        folder = FavoriteFolder(user_id=user_id, name=name, note=note,
                                sort=await self.next_folder_sort(db, user_id))
        db.add(folder)
        try:
            await db.flush()
        except IntegrityError as exc:
            raise ConflictError('同名收藏夹已存在') from exc
        return folder

    async def update_folder(self, db: AsyncSession, folder: FavoriteFolder, *,
                            name: str | None = None, note: str | None = None,
                            note_provided: bool = False, sort: int | None = None) -> FavoriteFolder:
        if name is not None:
            cleaned = name.strip()
            if not cleaned:
                raise ConflictError('收藏夹名称不能为空')
            duplicate = await db.scalar(select(FavoriteFolder.id).where(
                FavoriteFolder.user_id == folder.user_id,
                FavoriteFolder.name == cleaned,
                FavoriteFolder.id != folder.id))
            if duplicate is not None:
                raise ConflictError('同名收藏夹已存在')
            folder.name = cleaned
        if note_provided:
            folder.note = note
        if sort is not None:
            folder.sort = sort
        folder.updated_at = _utcnow()
        try:
            await db.flush()
        except IntegrityError as exc:
            raise ConflictError('同名收藏夹已存在') from exc
        return folder

    async def delete_folder(self, db: AsyncSession, folder: FavoriteFolder) -> None:
        await db.delete(folder)
        await db.flush()

    async def add_item(self, db: AsyncSession, folder: FavoriteFolder, question_id: int,
                       note: str | None) -> tuple[FavoriteItem, bool]:
        if await db.get(Question, question_id) is None:
            raise NotFoundError('题目不存在')
        existing = await db.scalar(select(FavoriteItem).where(
            FavoriteItem.folder_id == folder.id, FavoriteItem.question_id == question_id))
        if existing is not None:
            if note is not None:
                existing.note = note
                await db.flush()
            return existing, False
        current = await db.scalar(select(func.max(FavoriteItem.sort)).where(FavoriteItem.folder_id == folder.id))
        item = FavoriteItem(folder_id=folder.id, question_id=question_id, note=note,
                            sort=int(current or 0) + 1)
        db.add(item)
        await db.flush()
        return item, True

    async def get_item(self, db: AsyncSession, item_id: int, user_id: int) -> FavoriteItem:
        item = await db.scalar(
            select(FavoriteItem).join(FavoriteFolder, FavoriteFolder.id == FavoriteItem.folder_id)
            .where(FavoriteItem.id == item_id, FavoriteFolder.user_id == user_id))
        if item is None:
            raise NotFoundError('收藏记录不存在')
        return item

    async def remove_item(self, db: AsyncSession, item: FavoriteItem) -> None:
        await db.delete(item)
        await db.flush()

    async def list_items(self, db: AsyncSession, folder_id: int, page: int, page_size: int
                         ) -> tuple[list[tuple[FavoriteItem, Question, str | None]], int]:
        total = await db.scalar(select(func.count(FavoriteItem.id)).where(FavoriteItem.folder_id == folder_id)) or 0
        rows = await db.execute(
            select(FavoriteItem, Question, Subject.name)
            .join(Question, Question.id == FavoriteItem.question_id)
            .outerjoin(Subject, Subject.id == Question.subject_id)
            .where(FavoriteItem.folder_id == folder_id)
            .order_by(FavoriteItem.sort.asc(), FavoriteItem.id.asc())
            .offset((page - 1) * page_size).limit(page_size))
        return list(rows.all()), int(total)

    async def reorder(self, db: AsyncSession, folder_id: int, item_ids: list[int]) -> None:
        """全夹按当前顺序规范化，提交的子集按新顺序回填原位，只写变了的那几行。

        前端按页提交（一页 20 条），所以不能从 0 重新编号：那样第二页的条目会拿到
        第一页的序号。也不能只回填「这些条目自己的 sort 槽位」：`PATCH /items/{id}`
        允许把 sort 改成同一个值，重复槽位下无法表达顺序（12 条都是 sort=0 时，
        反转第一页会把第二页顶到前面）。这里统一成一种契约：
        先按 (sort, id) 取全夹稳定顺序并连续编号，再把提交的条目按新顺序放回它们
        原来占据的位置——未提交条目的相对顺序不变，重复 sort 也能收敛成唯一值。
        """
        rows = await db.execute(select(FavoriteItem).where(FavoriteItem.folder_id == folder_id)
                                .order_by(FavoriteItem.sort.asc(), FavoriteItem.id.asc()))
        ordered = list(rows.scalars())
        if not item_ids:
            return
        by_id = {item.id: item for item in ordered}
        if len(set(item_ids)) != len(item_ids) or any(item_id not in by_id for item_id in item_ids):
            raise NotFoundError('收藏记录不存在或不属于该收藏夹')
        positions = {item.id: index for index, item in enumerate(ordered)}
        slots = sorted(positions[item_id] for item_id in item_ids)
        for slot, item_id in zip(slots, item_ids):
            ordered[slot] = by_id[item_id]
        for index, item in enumerate(ordered):
            if item.sort != index:
                item.sort = index
        await db.flush()

    async def status(self, db: AsyncSession, user_id: int, question_ids: list[int]) -> dict[int, list[int]]:
        if not question_ids:
            return {}
        rows = await db.execute(
            select(FavoriteItem.question_id, FavoriteFolder.id)
            .join(FavoriteFolder, FavoriteFolder.id == FavoriteItem.folder_id)
            .where(FavoriteFolder.user_id == user_id, FavoriteItem.question_id.in_(question_ids))
            .order_by(FavoriteFolder.sort.asc(), FavoriteFolder.id.asc()))
        result: dict[int, list[int]] = {}
        for question_id, folder_id in rows.all():
            result.setdefault(question_id, []).append(folder_id)
        return result

    async def delete_items_for_questions(self, db: AsyncSession, question_ids: list[int]) -> int:
        if not question_ids:
            return 0
        rows = await db.execute(select(FavoriteItem).where(FavoriteItem.question_id.in_(question_ids)))
        items = list(rows.scalars())
        for item in items:
            await db.delete(item)
        await db.flush()
        return len(items)


    # ------------------------------------------------------------
    # 公开分享（每个夹最多一条）
    # ------------------------------------------------------------

    async def get_share_for_folder(self, db: AsyncSession, folder_id: int,
                                   user_id: int) -> FavoriteFolderShare | None:
        return await db.scalar(select(FavoriteFolderShare).where(
            FavoriteFolderShare.folder_id == folder_id,
            FavoriteFolderShare.user_id == user_id))

    async def get_share_by_token(self, db: AsyncSession, token: str) -> FavoriteFolderShare | None:
        return await db.scalar(select(FavoriteFolderShare).where(
            FavoriteFolderShare.token == token))

    async def save_share(self, db: AsyncSession, folder: FavoriteFolder, user_id: int, *,
                         password_hash: str | None, password_provided: bool,
                         expires_at, expires_provided: bool) -> FavoriteFolderShare:
        share = await self.get_share_for_folder(db, folder.id, user_id)
        if share is None:
            share = FavoriteFolderShare(
                user_id=user_id, folder_id=folder.id, token=FavoriteFolderShare.generate_token(),
                password_hash=password_hash, expires_at=expires_at)
            db.add(share)
        else:
            if password_provided:
                share.password_hash = password_hash
            if expires_provided:
                share.expires_at = expires_at
            share.updated_at = _utcnow()
        await db.flush()
        return share

    async def delete_share(self, db: AsyncSession, share: FavoriteFolderShare) -> None:
        await db.delete(share)
        await db.flush()

favorite_repo = FavoriteRepo()
