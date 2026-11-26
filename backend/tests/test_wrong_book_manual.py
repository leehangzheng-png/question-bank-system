"""Manual wrong-book API and practice integration."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models.practice import PracticeAnswer, PracticeSession
from app.models.question import Question
from app.models.subject import Subject
from app.models.user import User
from app.models.wrong_book import WrongBookItem
from app.services.auth_service import create_access_token


async def seed_questions(db, count=2):
    subject = Subject(name="错题本测试科目")
    db.add(subject)
    await db.flush()
    questions = [
        Question(subject_id=subject.id, type=3, difficulty=3,
                 content=f"错题本题干 {index}", answer=False)
        for index in range(count)
    ]
    db.add_all(questions)
    await db.flush()
    return questions


@pytest.mark.asyncio
async def test_add_is_idempotent_and_list_returns_manual_item(
    client, auth_headers, db_session,
) -> None:
    first, _second = await seed_questions(db_session)
    added = await client.post(f"/api/wrong-book/{first.id}", headers=auth_headers)
    assert added.status_code == 200, added.text
    assert added.json()["data"] == {"question_id": first.id, "created": True}

    repeated = await client.post(f"/api/wrong-book/{first.id}", headers=auth_headers)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["data"]["created"] is False
    assert await db_session.scalar(select(func.count(WrongBookItem.id))) == 1

    listed = await client.get("/api/wrong-book?page=1&page_size=20", headers=auth_headers)
    assert listed.status_code == 200, listed.text
    data = listed.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["question_id"] == first.id
    assert data["items"][0]["content"] == "错题本题干 0"
    assert data["items"][0]["answer"] is False
    assert data["items"][0]["collected_at"]


@pytest.mark.asyncio
async def test_remove_is_owner_scoped_and_missing_is_404(
    client, auth_headers, db_session, test_user,
) -> None:
    first, _second = await seed_questions(db_session)
    await client.post(f"/api/wrong-book/{first.id}", headers=auth_headers)

    other = User(username="wrong-book-other", password_hash="unused", role="user")
    db_session.add(other)
    await db_session.flush()
    other_headers = {"Authorization": "Bearer " + create_access_token(
        {"sub": other.username, "role": other.role})}

    missing = await client.delete(f"/api/wrong-book/{first.id}", headers=other_headers)
    assert missing.status_code == 404, missing.text
    still_there = await client.get("/api/wrong-book", headers=auth_headers)
    assert still_there.json()["data"]["total"] == 1

    removed = await client.delete(f"/api/wrong-book/{first.id}", headers=auth_headers)
    assert removed.status_code == 200, removed.text
    empty = await client.get("/api/wrong-book", headers=auth_headers)
    assert empty.json()["data"]["total"] == 0
    again = await client.delete(f"/api/wrong-book/{first.id}", headers=auth_headers)
    assert again.status_code == 404, again.text


@pytest.mark.asyncio
async def test_add_rejects_unknown_question(client, auth_headers) -> None:
    response = await client.post("/api/wrong-book/999999", headers=auth_headers)
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_wrong_book_mode_uses_only_manual_items(
    client, auth_headers, db_session, test_user,
) -> None:
    manual, auto_only = await seed_questions(db_session)
    await client.post(f"/api/wrong-book/{manual.id}", headers=auth_headers)

    session = PracticeSession(
        user_id=test_user.id, mode="random", filters={"_qids": [auto_only.id]},
        total_questions=1, answered_count=1, correct_count=0, is_completed=True,
        completed_at=None,
    )
    db_session.add(session)
    await db_session.flush()
    db_session.add(PracticeAnswer(
        session_id=session.id, question_id=auto_only.id,
        user_answer="true", is_correct=False,
    ))
    await db_session.flush()

    started = await client.post(
        "/api/practice/start", headers=auth_headers,
        json={"mode": "wrong_book", "filters": {"count": 100}},
    )
    assert started.status_code == 200, started.text
    data = started.json()["data"]
    assert data["session"]["total_questions"] == 1
    created = await db_session.get(PracticeSession, data["session"]["id"])
    assert created.filters["_qids"] == [manual.id]


@pytest.mark.asyncio
async def test_practice_stats_wrong_count_is_manual_count(
    client, auth_headers, db_session, test_user,
) -> None:
    manual, auto_only = await seed_questions(db_session)
    await client.post(f"/api/wrong-book/{manual.id}", headers=auth_headers)
    session = PracticeSession(
        user_id=test_user.id, mode="random", filters={"_qids": [auto_only.id]},
        total_questions=1, answered_count=1, correct_count=0, is_completed=True,
    )
    db_session.add(session)
    await db_session.flush()
    db_session.add(PracticeAnswer(
        session_id=session.id, question_id=auto_only.id,
        user_answer="true", is_correct=False,
    ))
    await db_session.flush()

    stats = await client.get("/api/practice/stats", headers=auth_headers)
    assert stats.status_code == 200, stats.text
    assert stats.json()["data"]["wrong_count"] == 1
