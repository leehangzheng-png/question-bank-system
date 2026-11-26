"""试卷 Repository — CRUD、题目管理。"""
from __future__ import annotations

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, joinedload

from app.exceptions import ConflictError
from app.services.paper_service import validate_stored_paper
from app.models.paper import Paper
from app.models.question import Question
from app.repositories.base import BaseRepository


class PaperRepo(BaseRepository[Paper]):
    """试卷数据访问。"""

    model = Paper

    # ------------------------------------------------------------
    # 基础查询
    # ------------------------------------------------------------

    async def list_by_user(
        self,
        db: AsyncSession,
        user_id: int,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Paper], int]:
        """分页列出用户的试卷。"""
        base = select(Paper).where(Paper.user_id == user_id)

        # 计数
        count_q = select(func.count()).select_from(base.subquery())
        total = (await db.execute(count_q)).scalar() or 0

        # 分页
        offset = (page - 1) * page_size
        stmt = base.order_by(Paper.updated_at.desc(), Paper.id.desc()).offset(offset).limit(page_size)
        result = await db.execute(stmt)
        papers = list(result.scalars().all())

        return papers, total

    async def get_by_id_for_user(
        self, db: AsyncSession, paper_id: int, user_id: int, *, current_read: bool = False,
    ) -> Paper | None:
        """按 ID 查询指定用户的试卷，防止跨用户访问。"""
        stmt = select(Paper).where(
            Paper.id == paper_id,
            Paper.user_id == user_id,
        )
        if current_read:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    # ------------------------------------------------------------
    # 题目管理
    # ------------------------------------------------------------

    async def strip_questions(self, db: AsyncSession, qids: set[int]) -> int:
        """从所有试卷中移除指定题目（题目被删除时调用），并重算总分。

        Args:
            db: 数据库会话。
            qids: 被删除的题目 ID 集合。

        Returns:
            受影响的试卷数量。
        """
        if not qids:
            return 0

        from app.services.image_lifecycle import fence
        await fence(db)
        result = await db.execute(select(Paper).order_by(Paper.id).with_for_update()
                                  .execution_options(populate_existing=True))
        affected = 0
        for paper in result.scalars():
            items = paper.question_ids_order or []
            filtered = [it for it in items if it.get("qid") not in qids]
            if len(filtered) != len(items):
                paper.question_ids_order = filtered
                paper.total_score = paper.compute_total_score()
                paper.version += 1
                affected += 1
        await db.flush()
        return affected

    # ------------------------------------------------------------
    # 题目数据加载
    # ------------------------------------------------------------

    async def load_questions_for_paper(
        self, db: AsyncSession, paper: Paper, *, current_read: bool = False
    ) -> list[dict]:
        """加载试卷中所有题目的完整数据，保持试卷中的顺序。

        Returns:
            [{"qid":1,"score":5,"question":Question,...}, ...]
        """
        items = validate_stored_paper(paper)
        qids = [item['qid'] for item in items]
        if not qids:
            return []

        # 批量查询
        stmt = (
            select(Question)
            .where(Question.id.in_(qids))
            .options(selectinload(Question.tags), selectinload(Question.subject))
        )
        if current_read:
            stmt = select(Question).where(Question.id.in_(qids)).options(
                joinedload(Question.tags), joinedload(Question.subject)).with_for_update().execution_options(populate_existing=True)
        result = await db.execute(stmt)
        questions_by_id: dict[int, Question] = {
            q.id: q for q in result.unique().scalars().all()
        }

        if set(questions_by_id) != set(qids):
            raise ConflictError("试卷引用了不存在的题目，请重新保存完整题单")

        # 按试卷顺序构建结果
        output = []
        for item in items:
            qid = item.get("qid")
            q = questions_by_id.get(qid)
            if q is None:
                continue
            output.append({
                "qid": qid,
                "score": item.get("score", 5),
                "id": q.id,
                "type": q.type,
                "content": q.content,
                "options": q.options_list,
                "answer": q.get_answer_display(),
                "explanation": q.explanation,
                "difficulty": q.difficulty,
                "images": q.images,
                "subject_name": q.subject.name if q.subject else None,
                "tags": [
                    {"id": t.id, "name": t.name} for t in (q.tags or [])
                ],
            })

        return output
