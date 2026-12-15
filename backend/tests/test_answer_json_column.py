"""questions.answer 是 JSON 列：写入/读取都必须保持合法 JSON。

历史事故：把 answer 当纯文本改写（'A' 覆盖 '"A"'）后，SQLAlchemy 的 JSON
反序列化在每次读取时抛 JSONDecodeError，题目列表与科目树整体 500。
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select, text

from app.models.question import Question
from app.models.subject import Subject


async def _subject(db_session) -> Subject:
    subject = Subject(name="测试科目", parent_id=None, sort=0)
    db_session.add(subject)
    await db_session.commit()
    return subject


@pytest.mark.asyncio
async def test_answer_round_trip_stays_valid_json(db_session):
    subject = await _subject(db_session)
    question = Question(
        type=1, content="题干", options=["A", "B"], answer="A",
        answer_status="confirmed", subject_id=subject.id, difficulty=3,
    )
    db_session.add(question)
    await db_session.commit()

    raw = (await db_session.execute(
        text("SELECT answer FROM questions WHERE id = :qid"), {"qid": question.id})).scalar_one()
    assert raw == '"A"', "JSON 列里应存 JSON 文本"
    assert json.loads(raw) == "A"

    loaded = (await db_session.execute(
        select(Question).where(Question.id == question.id))).scalar_one()
    assert loaded.answer == "A"
    assert loaded.get_answer_display() == "A"


@pytest.mark.asyncio
async def test_plain_text_answer_would_break_reading(db_session):
    """反例：直接写纯文本（不带引号）会让整行读取失败——这正是事故形态。"""
    subject = await _subject(db_session)
    question = Question(
        type=1, content="题干2", options=["A", "B"], answer="A",
        answer_status="confirmed", subject_id=subject.id, difficulty=3,
    )
    db_session.add(question)
    await db_session.commit()
    await db_session.execute(
        text("UPDATE questions SET answer = 'A' WHERE id = :qid"), {"qid": question.id})
    await db_session.commit()

    with pytest.raises(Exception) as info:
        await db_session.execute(select(Question).where(Question.id == question.id))
    assert "Expecting value" in str(info.value)


@pytest.mark.asyncio
async def test_unwrap_helper_keeps_orm_values_unchanged():
    from app.services.answer_format import unwrap_json_encoded

    # ORM 已经反序列化好的值不该再被动
    assert unwrap_json_encoded("A") == "A"
    assert unwrap_json_encoded(True) is True
    assert unwrap_json_encoded(["A", "C"]) == ["A", "C"]