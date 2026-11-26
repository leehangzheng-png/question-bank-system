"""新建/编辑题目后会自动排一次判档：这里只验证"排了没有、什么时候不排"。"""

import pytest

from app.services import difficulty_service
from tests.test_difficulty_auto import FakeClient, _patch_client


async def _subject(client, auth_headers, name="自动判档科目"):
    resp = await client.post("/api/subjects/", json={"name": name}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["id"]


async def test_creating_a_question_schedules_auto_judging(client, auth_headers, monkeypatch):
    scheduled = []
    monkeypatch.setattr(difficulty_service, "schedule", lambda qid: scheduled.append(qid))
    subject_id = await _subject(client, auth_headers)
    resp = await client.post("/api/questions/", json={
        "type": 4, "subject_id": subject_id, "difficulty": 3,
        "content": "计算 $2+2$", "answer": "4",
    }, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert scheduled == [resp.json()["data"]["id"]]


async def test_updating_with_explicit_difficulty_does_not_reschedule(client, auth_headers, monkeypatch):
    scheduled = []
    monkeypatch.setattr(difficulty_service, "schedule", lambda qid: scheduled.append(qid))
    subject_id = await _subject(client, auth_headers, "改星级科目")
    created = await client.post("/api/questions/", json={
        "type": 4, "subject_id": subject_id, "difficulty": 3,
        "content": "计算 $3+3$", "answer": "6",
    }, headers=auth_headers)
    question_id = created.json()["data"]["id"]
    scheduled.clear()
    # 用户明确改了星级：尊重用户，不排判档
    resp = await client.put(f"/api/questions/{question_id}", json={
        "difficulty": 5, "type": 4, "subject_id": subject_id,
        "content": "计算 $3+3$", "answer": "6",
    }, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert scheduled == []
    # 只改题干（没给 difficulty）：应当重排判档
    scheduled.clear()
    resp = await client.put(f"/api/questions/{question_id}", json={
        "type": 4, "subject_id": subject_id, "content": "计算 $4+4$", "answer": "8",
    }, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert scheduled == [question_id]
