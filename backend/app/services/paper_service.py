"""Atomic paper writes; one lock order shared with question deletion/export."""
from __future__ import annotations
import math
from pydantic import ValidationError as ContractError
from sqlalchemy import select, update, delete
from sqlalchemy.orm import noload
from sqlalchemy.ext.asyncio import AsyncSession
from app.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.paper import Paper
from app.models.question import Question
from app.schemas.paper_schema import QuestionScoreItem, PaperCreate


def validate_items(items, *, historical=False) -> list[dict]:
    error = ConflictError if historical else ValidationError
    try:
        if not isinstance(items, list) or len(items) > 100:
            raise ValueError('invalid question list')
        parsed = [QuestionScoreItem.model_validate(item).model_dump() for item in items]
        if len({item['qid'] for item in parsed}) != len(parsed):
            raise ValueError('duplicate questions')
    except (ContractError, ValueError, TypeError) as exc:
        raise error('试卷题单无效，请检查重复题号、配分及数量') from exc
    return parsed


def validate_stored_paper(paper: Paper) -> list[dict]:
    items = validate_items(paper.question_ids_order, historical=True)
    expected = math.fsum(item['score'] for item in items)
    if not math.isfinite(paper.total_score) or not math.isclose(paper.total_score, expected, abs_tol=1e-8):
        raise ConflictError('试卷总分与题单不一致，请重新保存完整题单')
    return items


async def validate_references(db: AsyncSession, items: list[dict]) -> None:
    qids = sorted(item['qid'] for item in items)
    if not qids:
        return
    found = set((await db.execute(select(Question.id).where(Question.id.in_(qids))
        .order_by(Question.id).with_for_update())).scalars())
    if found != set(qids):
        raise NotFoundError('试卷包含已删除或不存在的题目，请重新选题')


class PaperService:
    async def _owned(self, db, paper_id, user_id, version):
        from app.services.image_lifecycle import fence
        await fence(db)
        paper = (await db.execute(select(Paper).where(Paper.id == paper_id,
            Paper.user_id == user_id).options(noload(Paper.user)).with_for_update()
            .execution_options(populate_existing=True))).scalar_one_or_none()
        if paper is None:
            raise NotFoundError(f'试卷 {paper_id} 不存在')
        if version is None:
            raise ValidationError('请提供读取试卷时的version')
        if paper.version != version:
            raise ConflictError('试卷已被修改，请重新加载后再保存')
        return paper

    async def create(self, db: AsyncSession, user_id: int, body: PaperCreate) -> Paper:
        from app.services.image_lifecycle import fence
        await fence(db)
        items = validate_items([item.model_dump() for item in body.question_ids_order])
        await validate_references(db, items)
        paper = Paper(user_id=user_id, title=body.title, description=body.description,
            question_ids_order=items, total_score=math.fsum(item['score'] for item in items),
            time_limit_minutes=body.time_limit_minutes, version=1)
        db.add(paper)
        await db.flush()
        return paper

    async def mutate(self, db: AsyncSession, paper_id: int, user_id: int,
                     version: int | None, changes: dict, operation: str = 'save') -> Paper:
        paper = await self._owned(db, paper_id, user_id, version)
        values = dict(changes)
        if operation == 'add':
            values = {'question_ids_order': validate_stored_paper(paper) + changes['items']}
        elif operation == 'remove':
            current = validate_stored_paper(paper)
            if not set(changes['qids']) <= {item['qid'] for item in current}:
                raise ValidationError('要移除的题目不在试卷中')
            values = {'question_ids_order': [item for item in current if item['qid'] not in changes['qids']]}
        elif operation == 'reorder':
            values = {'question_ids_order': changes['items']}
        items = validate_items(values.get('question_ids_order', paper.question_ids_order))
        await validate_references(db, items)
        values.update(question_ids_order=items, total_score=math.fsum(item['score'] for item in items),
                      version=paper.version + 1)
        result = await db.execute(update(Paper).where(Paper.id == paper_id,
            Paper.user_id == user_id, Paper.version == version).values(**values)
            .execution_options(synchronize_session=False))
        if result.rowcount != 1:
            raise ConflictError('试卷已被修改，请重新加载后再保存')
        await db.flush()
        await db.refresh(paper)
        return paper

    async def delete(self, db: AsyncSession, paper_id: int, user_id: int, version: int | None) -> None:
        await self._owned(db, paper_id, user_id, version)
        result = await db.execute(delete(Paper).where(Paper.id == paper_id,
            Paper.user_id == user_id, Paper.version == version).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            raise ConflictError('试卷已被修改，请重新加载后再删除')
        await db.flush()


paper_service = PaperService()
