"""题目 Repository — 分页搜索、筛选、批量操作。"""

from __future__ import annotations

from sqlalchemy import select, func, Select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, raiseload

from app.models.question import Question
from app.schemas.question_filter import QuestionFilter
from app.repositories.question_filters import apply_question_filter, expand_subject_scope
from app.repositories.base import BaseRepository


class QuestionRepo(BaseRepository[Question]):
    """题目数据访问。"""

    model = Question

    async def get_search_page(self, db, *, after_id=0, page_size=256,
                              subject_id=None, qtype=None, difficulty=None, tag_ids=None, answer_status=None):
        """Keyset scan; avoid loading tags/subject into a search snapshot."""
        stmt = select(Question).options(raiseload('*')).where(Question.id > after_id)
        filters = await expand_subject_scope(db, QuestionFilter(subject_id=subject_id, type=qtype,
            difficulty=difficulty, tag_ids=tag_ids, answer_status=answer_status))
        stmt = apply_question_filter(stmt, filters)
        return list((await db.execute(stmt.order_by(Question.id).limit(page_size))).scalars())

    async def get_search_tags(self, db, ids):
        """Load only final top-k tag metadata, never the scanned corpus relations."""
        from app.models.question_tag import QuestionTag
        from app.models.tag import Tag
        result = {qid: [] for qid in ids}
        if ids:
            rows = await db.execute(select(QuestionTag.question_id, Tag.id, Tag.name)
                .join(Tag, Tag.id == QuestionTag.tag_id).where(QuestionTag.question_id.in_(ids))
                .order_by(QuestionTag.question_id, Tag.id))
            for qid, tid, name in rows:
                result[qid].append({'id': tid, 'name': name})
        return result

    # ------------------------------------------------------------
    # 基础查询
    # ------------------------------------------------------------

    def _with_relations(self, stmt: Select) -> Select:
        """为查询添加关联预加载。"""
        return stmt.options(
            selectinload(Question.tags),
            selectinload(Question.subject),
        )

    async def get_by_id_full(
        self, db: AsyncSession, question_id: int
    ) -> Question | None:
        """按 ID 查询题目（含关联数据）。"""
        stmt = self._with_relations(
            select(Question).where(Question.id == question_id)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    # ------------------------------------------------------------
    # 搜索 + 筛选 + 分页
    # ------------------------------------------------------------

    async def search(
        self,
        db: AsyncSession,
        *,
        keyword: str | None = None,
        type: int | None = None,
        subject_id: int | None = None,
        difficulty: int | list[int] | None = None,
        tag_id: int | list[int] | None = None,
        filters: QuestionFilter | None = None,
        favorite_user_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Question], int]:
        """搜索题目（分页 + 多条件筛选）。

        difficulty / tag_id 支持单个值或值列表（IN 查询）。

        Returns:
            (题目列表, 总记录数)
        """
        if filters is None:
            filters = QuestionFilter(keyword=keyword, type=type, subject_id=subject_id,
                difficulty=difficulty, tag_ids=tag_id if isinstance(tag_id, list)
                else [tag_id] if tag_id is not None else None)
        filters = await expand_subject_scope(db, filters)
        base_query = self._with_relations(apply_question_filter(
            select(Question), filters, favorite_user_id=favorite_user_id))

        # 计数
        count_query = select(func.count()).select_from(base_query.subquery())
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        # 分页 + 排序
        offset = (page - 1) * page_size
        paginated_query = (
            base_query
            .order_by(Question.updated_at.desc(), Question.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        result = await db.execute(paginated_query)
        questions = list(result.scalars().all())

        return questions, total

    # ------------------------------------------------------------
    # 批量操作
    # ------------------------------------------------------------

    async def get_by_ids(
        self, db: AsyncSession, ids: list[int]
    ) -> list[Question]:
        """按 ID 列表批量查询。"""
        result = await db.execute(select(Question).where(Question.id.in_(ids)))
        return list(result.scalars().all())

    async def batch_delete(self, db: AsyncSession, ids: list[int]) -> int:
        """批量删除题目。

        Returns:
            实际删除的记录数。
        """
        questions = await self.get_by_ids(db, ids)
        for q in questions:
            await db.delete(q)
        await db.flush()
        return len(questions)
