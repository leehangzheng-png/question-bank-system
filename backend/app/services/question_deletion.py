"""Keep graded practice history readable; pending questions may be skipped."""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ConflictError
from app.models.question import Question
from app.models.practice import PracticeAnswer


async def validate_question_deletion(db: AsyncSession, question_ids: list[int]) -> None:
    # Lock existing targets in a stable order before checking committed grades.
    ids = list((await db.execute(select(Question.id).where(Question.id.in_(question_ids))
        .order_by(Question.id).with_for_update())).scalars())
    if not ids:
        return
    answer = (await db.execute(select(PracticeAnswer.id).where(PracticeAnswer.question_id.in_(ids))
        .order_by(PracticeAnswer.id).limit(1).with_for_update())).first()
    if answer is not None:
        raise ConflictError('题目已有练习作答记录，不能删除；请保留历史题目')
