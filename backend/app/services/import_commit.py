"""Shared question-write contract for smart and quick import confirmations."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.exceptions import BadRequestError
from app.config import settings
from app.schemas.question import QuestionCreate
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.services.answer_format import has_known_answer


def require_known_import_answer(answer: Any, question_type: int) -> None:
    """Unknown answers must stay in preview; they cannot become graded questions."""
    if not has_known_answer(answer, question_type):
        raise BadRequestError("答案缺失或无法识别，请人工补全答案后再导入")


async def resolve_import_targets(
    session: AsyncSession,
    subject_id: int | None,
    tag_ids: list[int],
) -> tuple[int, list[Tag]]:
    """Validate the destination and return tags bound to this DB session."""
    target_subject_id = subject_id if subject_id is not None else settings.IMPORT_DEFAULT_SUBJECT_ID
    if target_subject_id is None:
        raise BadRequestError("请选择导入科目，或配置有效的 IMPORT_DEFAULT_SUBJECT_ID")
    if type(target_subject_id) is not int or target_subject_id <= 0:
        raise BadRequestError("科目 ID 必须为正整数")
    if not isinstance(tag_ids, list) or any(type(t) is not int or t <= 0 for t in tag_ids):
        raise BadRequestError("标签 ID 必须为正整数数组")
    # A write target must be a current read. A plain MySQL SELECT can reuse
    # the snapshot opened by authentication and accept an already deleted row.
    if await session.scalar(select(Subject.id).where(
        Subject.id == target_subject_id).with_for_update()) is None:
        raise BadRequestError("科目不存在")
    if len(set(tag_ids)) != len(tag_ids):
        raise BadRequestError("标签 ID 重复")
    if not tag_ids:
        return target_subject_id, []
    tags = list((await session.execute(
        select(Tag).options(lazyload(Tag.questions)).where(Tag.id.in_(tag_ids)).with_for_update()
    )).scalars().all())
    if {tag.id for tag in tags} != set(tag_ids):
        raise BadRequestError("标签不存在")
    return target_subject_id, tags


def build_import_question(
    *,
    question_type: int,
    subject_id: int,
    difficulty: int,
    content: str,
    options: list[str] | None,
    answer: Any,
    explanation: str | None,
    tags: list[Tag],
    images: list[str] | None = None,
    allow_unknown_answer: bool = False,
) -> Question:
    """Normalize once, then hash exactly what will be persisted.

    `allow_unknown_answer` 只给"批量导入 + 用户显式选了答案未知也入库"这一条路用：
    题目照常落库但 answer_status 由模型事件算成 unknown（待补清单），练习抽题会跳过它。
    普通导入/确认路径保持"答案未知不得发布"。
    """
    if not allow_unknown_answer:
        require_known_import_answer(answer, question_type)
    if not content or not content.strip():
        raise BadRequestError("题干不能为空")
    if allow_unknown_answer and not has_known_answer(answer, question_type):
        # 待补题：答案本来就是空的（或不可识别），跳过 QuestionCreate 的答案强校验；
        # answer_status 由模型事件按实际值算成 unknown，练习抽题会跳过。
        normalized_answer = answer if answer not in (None, [], '') else ''
    else:
        try:
            normalized_answer = QuestionCreate(type=question_type, subject_id=subject_id,
                difficulty=difficulty, content=content, options=options, answer=answer,
                explanation=explanation).answer
        except ValueError as exc:
            raise BadRequestError("题目字段无效，请核对题型、选项、题干和答案") from exc
    question = Question(
        type=question_type,
        subject_id=subject_id,
        difficulty=difficulty,
        content=content,
        options=options,
        answer=normalized_answer,
        explanation=explanation,
        images=images,
        content_hash=Question.compute_hash(
            content, question_type, options, normalized_answer,
        ),
    )
    question.tags = list(tags)
    return question
