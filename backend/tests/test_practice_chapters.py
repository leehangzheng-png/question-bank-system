"""Practice chapter multi-select filters."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models.practice import PracticeSession
from app.models.question import Question
from app.models.subject import Subject


async def seed_chapter_tree(db):
    root = Subject(name="章节练习数学")
    other = Subject(name="章节练习语文")
    db.add_all([root, other])
    await db.flush()
    grade8 = Subject(name="八年级", parent_id=root.id)
    grade9 = Subject(name="九年级", parent_id=root.id)
    other_grade = Subject(name="其他科目年级", parent_id=other.id)
    db.add_all([grade8, grade9, other_grade])
    await db.flush()
    ch11 = Subject(name="11 三角形", parent_id=grade8.id)
    ch12 = Subject(name="12 全等三角形", parent_id=grade8.id)
    ch21 = Subject(name="21 一元二次方程", parent_id=grade9.id)
    other_ch = Subject(name="其他章节", parent_id=other_grade.id)
    db.add_all([ch11, ch12, ch21, other_ch])
    await db.flush()
    questions = [
        Question(subject_id=ch11.id, type=3, difficulty=3, content="章节题 11", answer=False),
        Question(subject_id=ch12.id, type=3, difficulty=3, content="章节题 12", answer=False),
        Question(subject_id=ch21.id, type=3, difficulty=3, content="章节题 21", answer=False),
        Question(subject_id=other_ch.id, type=3, difficulty=3, content="章节题 其他", answer=False),
    ]
    db.add_all(questions)
    await db.flush()
    return {
        "root": root, "other": other,
        "grade8": grade8, "grade9": grade9, "other_grade": other_grade,
        "ch11": ch11, "ch12": ch12, "ch21": ch21, "other_ch": other_ch,
        "questions": questions,
    }


async def start(client, auth_headers, filters):
    return await client.post(
        "/api/practice/start",
        headers=auth_headers,
        json={"mode": "sequential", "filters": {"count": 100, **filters}},
    )


@pytest.mark.asyncio
async def test_multiple_chapters_select_only_their_questions(
    client, auth_headers, db_session,
) -> None:
    ids = await seed_chapter_tree(db_session)
    response = await start(client, auth_headers, {
        "subject_id": ids["root"].id,
        "chapter_ids": [ids["ch11"].id, ids["ch12"].id],
    })
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["session"]["total_questions"] == 2
    session = await db_session.get(PracticeSession, data["session"]["id"])
    assert set(session.filters["_qids"]) == {ids["questions"][0].id, ids["questions"][1].id}
    assert session.filters["chapter_ids"] == [ids["ch11"].id, ids["ch12"].id]


@pytest.mark.asyncio
async def test_single_chapter_is_supported(client, auth_headers, db_session) -> None:
    ids = await seed_chapter_tree(db_session)
    response = await start(client, auth_headers, {
        "subject_id": ids["root"].id,
        "chapter_ids": [ids["ch21"].id],
    })
    assert response.status_code == 200, response.text
    session = await db_session.get(PracticeSession, response.json()["data"]["session"]["id"])
    assert session.filters["_qids"] == [ids["questions"][2].id]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["missing_subject", "foreign", "non_leaf", "unknown"])
async def test_invalid_chapters_are_rejected_without_creating_session(
    client, auth_headers, db_session, kind,
) -> None:
    ids = await seed_chapter_tree(db_session)
    chapter_ids = {
        "missing_subject": [ids["ch11"].id],
        "foreign": [ids["other_ch"].id],
        "non_leaf": [ids["grade8"].id],
        "unknown": [999999],
    }[kind]
    filters = {"chapter_ids": chapter_ids}
    if kind != "missing_subject":
        filters["subject_id"] = ids["root"].id
    before = await db_session.scalar(select(func.count(PracticeSession.id)))
    response = await start(client, auth_headers, filters)
    assert response.status_code == 400, response.text
    after = await db_session.scalar(select(func.count(PracticeSession.id)))
    assert after == before
