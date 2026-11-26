"""API-02: static batch analyze endpoint must not be shadowed by question ID."""

from contextlib import asynccontextmanager

import pytest

from app.api import analyze as analyze_api
from tests.conftest import create_test_question, create_test_subject


@pytest.mark.asyncio
async def test_authenticated_batch_analyze_reaches_batch_handler(
    client, db_session, auth_headers, monkeypatch
) -> None:
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(
        client, subject["id"], headers=auth_headers
    )

    @asynccontextmanager
    async def test_session():
        yield db_session

    async def fake_analyze(content, question_type, options):
        return {"knowledge_points": ["point"], "suggested_tags": ["tag"], "suggested_subject": "", "difficulty_assessment": 3}

    monkeypatch.setattr(analyze_api, "async_session_factory", test_session)
    monkeypatch.setattr(analyze_api.suggest_service, "analyze", fake_analyze)

    response = await client.post(
        "/api/analyze/batch",
        json={"question_ids": [question["id"]], "apply": False},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["results"] == [{
        "question_id": question["id"],
        "knowledge_points": ["point"],
        "suggested_tags": ["tag"],
        "suggested_subject": "",
        "difficulty_assessment": 3,
    }]
    assert data["applied_tags"] == 0


@pytest.mark.asyncio
async def test_single_analyze_and_missing_id_keep_existing_contract(
    client, auth_headers, monkeypatch
) -> None:
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(
        client, subject["id"], headers=auth_headers
    )

    async def fake_analyze(content, question_type, options):
        return {"knowledge_points": ["single"], "suggested_tags": [], "suggested_subject": "", "difficulty_assessment": 3}

    monkeypatch.setattr(analyze_api.suggest_service, "analyze", fake_analyze)

    response = await client.post(
        f"/api/analyze/{question['id']}", headers=auth_headers
    )
    assert response.status_code == 200
    assert response.json()["data"]["knowledge_points"] == ["single"]

    missing = await client.post("/api/analyze/999999", headers=auth_headers)
    assert missing.status_code == 404
