"""Practice session finish/settlement contract."""
from __future__ import annotations

from uuid import uuid4

import pytest

from app.models.practice import PracticeSession
from app.models.question import Question
from app.models.subject import Subject


async def seed_questions(db, count: int = 3) -> list[Question]:
    subject = Subject(name="Finish practice subject")
    db.add(subject)
    await db.flush()
    questions = [
        Question(subject_id=subject.id, type=3, difficulty=3,
                 content=f"判断练习 {index}", answer=False)
        for index in range(count)
    ]
    db.add_all(questions)
    await db.flush()
    return questions


async def start_sequential(client, auth_headers, count: int) -> int:
    response = await client.post(
        "/api/practice/start",
        headers=auth_headers,
        json={"mode": "sequential", "filters": {"count": count}},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["session"]["id"]


@pytest.mark.asyncio
async def test_finish_early_settles_answered_only_and_is_idempotent(
    client, auth_headers, db_session,
) -> None:
    await seed_questions(db_session)
    session_id = await start_sequential(client, auth_headers, 3)

    session = await db_session.get(PracticeSession, session_id)
    qids = list(session.filters["_qids"])
    first = qids[0]
    answered = await client.post(
        f"/api/practice/session/{session_id}/answer",
        headers=auth_headers,
        json={"question_id": first, "answer": False, "time_spent_ms": 5,
              "submission_id": uuid4().hex},
    )
    assert answered.status_code == 200, answered.text

    finished = await client.post(
        f"/api/practice/session/{session_id}/finish", headers=auth_headers,
    )
    assert finished.status_code == 200, finished.text
    data = finished.json()["data"]
    assert data["is_completed"] is True
    assert data["answered_count"] == 1
    assert data["total_questions"] == 3
    assert data["accuracy"] == 100.0
    assert data["skipped_count"] == 0

    detail = await client.get(
        f"/api/practice/session/{session_id}", headers=auth_headers,
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["is_completed"] is True
    assert detail.json()["data"]["completed_at"] is not None

    nxt = await client.get(
        f"/api/practice/session/{session_id}/next", headers=auth_headers,
    )
    assert nxt.status_code == 200, nxt.text
    assert nxt.json()["data"]["completed"] is True

    again = await client.post(
        f"/api/practice/session/{session_id}/answer",
        headers=auth_headers,
        json={"question_id": qids[1], "answer": False},
    )
    assert again.status_code == 400, again.text
    assert "已完成" in again.json()["msg"]

    repeat = await client.post(
        f"/api/practice/session/{session_id}/finish", headers=auth_headers,
    )
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["data"]["is_completed"] is True
    assert repeat.json()["data"]["answered_count"] == 1


@pytest.mark.asyncio
async def test_finish_without_answers_is_a_zero_accuracy_settlement(
    client, auth_headers, db_session,
) -> None:
    await seed_questions(db_session, 2)
    session_id = await start_sequential(client, auth_headers, 2)

    finished = await client.post(
        f"/api/practice/session/{session_id}/finish", headers=auth_headers,
    )
    assert finished.status_code == 200, finished.text
    data = finished.json()["data"]
    assert data["is_completed"] is True
    assert data["answered_count"] == 0
    assert data["total_questions"] == 2
    assert data["accuracy"] == 0.0

    detail = await client.get(
        f"/api/practice/session/{session_id}", headers=auth_headers,
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["remaining"] == 2


@pytest.mark.asyncio
async def test_finish_requires_authentication(client, auth_headers, db_session) -> None:
    await seed_questions(db_session)
    session_id = await start_sequential(client, auth_headers, 3)
    response = await client.post(f"/api/practice/session/{session_id}/finish")
    assert response.status_code == 401, response.text
