"""AI-03: diagnose real HTTP/LLM boundaries, without external inference."""
import asyncio
import json

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.database as database
from app.api import analyze as analyze_api
from app.api import solve as solve_api
from app.database import Base, get_db, install_sqlite_foreign_keys
from app.main import app
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.user import User
from app.services.auth_service import create_access_token
from app.services.llm_client import LLMClient, LLMError
from app.services.tag_suggest_service import TagSuggestService

GOOD = {"knowledge_points": ["数学"], "suggested_tags": ["共用标签"],
        "suggested_subject": "数学", "difficulty_assessment": 3}


def mock_ai(monkeypatch, handler, service=None):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    client = LLMClient(api_key="isolated-key", api_base="https://ai.invalid", model="fixture", provider="openai")
    if service is not None:
        monkeypatch.setattr(service, "_client", client)
    return client


def upstream(text, **extra):
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}, **extra}]})


@pytest.mark.parametrize("value", [
    "{}", "not JSON", 'prefix {"knowledge_points": []} suffix', '[]',
    json.dumps({**GOOD, "suggested_tags": "not-a-list"}),
    json.dumps({**GOOD, "knowledge_points": [123]}),
    json.dumps({**GOOD, "suggested_subject": []}),
    json.dumps({**GOOD, "difficulty_assessment": True}),
    json.dumps({**GOOD, "difficulty_assessment": "3"}),
    json.dumps({**GOOD, "difficulty_assessment": 9}),
    json.dumps({**GOOD, "suggested_tags": ["a" * 51]}),
    json.dumps({**GOOD, "suggested_tags": ["   "]}),
    json.dumps({**GOOD, "suggested_tags": ["a", "b", "c", "d", "e"]}),
    json.dumps({**GOOD, "knowledge_points": ["a", "b", "c", "d", "e", "f"]}),
    json.dumps({**GOOD, "extra": "not allowed"}),
    '{"knowledge_points":[],"suggested_tags":[],"suggested_subject":"","difficulty_assessment":2,"difficulty_assessment":4}',
])
async def test_bad_analysis_output_is_diagnostic_not_empty_success(monkeypatch, value):
    service = TagSuggestService()
    mock_ai(monkeypatch, lambda request: upstream(value), service)
    with pytest.raises(LLMError):
        await service.analyze("private stem", 3)


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError])
async def test_analysis_does_not_swallow_redacted_transport_errors(monkeypatch, error):
    service = TagSuggestService()
    def fail(request):
        raise error("private upstream key and source", request=request)
    mock_ai(monkeypatch, fail, service)
    with pytest.raises(LLMError) as caught:
        await service.analyze("private stem", 3)
    assert "private" not in str(caught.value)


async def test_common_client_converts_invalid_url(monkeypatch):
    client = mock_ai(monkeypatch, lambda request: upstream("text"))
    monkeypatch.setattr(client, "_api_base", "https://ai.invalid:bad-port")
    with pytest.raises(LLMError):
        await client.chat("private stem")


@pytest.mark.parametrize("reason", ["length", "content_filter", "tool_calls"])
async def test_common_client_rejects_explicitly_incomplete_text(monkeypatch, reason):
    client = mock_ai(monkeypatch, lambda request: upstream(json.dumps(GOOD), finish_reason=reason))
    with pytest.raises(LLMError):
        await client.chat("private stem")


async def test_valid_analysis_remains_complete(monkeypatch):
    service = TagSuggestService()
    mock_ai(monkeypatch, lambda request: upstream(json.dumps(GOOD)), service)
    assert await service.analyze("source", 3) == GOOD


@pytest.mark.parametrize("boundary", ["analysis", "envelope"])
async def test_deep_upstream_json_is_redacted_llm_error(monkeypatch, boundary):
    deep = "[" * 2000 + "0" + "]" * 2000
    service = TagSuggestService()
    client = mock_ai(monkeypatch, lambda request: upstream(deep) if boundary == "analysis"
                     else httpx.Response(200, content=deep.encode()), service)
    with pytest.raises(LLMError):
        if boundary == "analysis": await service.analyze("private source", 3)
        else: await client.chat("private source")


@pytest_asyncio.fixture
async def ai_db(tmp_path, monkeypatch):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "analysis.db"}', connect_args={"timeout": 2})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with maker() as db:
        subject = Subject(name="Original subject")
        user = User(username="ai-admin", password_hash="fixture-only", role="admin")
        viewer = User(username="ai-viewer", password_hash="fixture-only", role="user")
        db.add_all([subject, user, viewer]); await db.flush()
        questions = [Question(type=3, subject_id=subject.id, content=f"AI source {i}", answer=False, difficulty=3, answer_status="confirmed") for i in range(2)]
        db.add_all(questions); await db.commit()
        ids = {"qids": [q.id for q in questions], "subject": subject.id, "admin": user.id, "viewer": viewer.id}
    active = set()
    event.listen(engine.sync_engine, "begin", lambda connection: active.add(id(connection)))
    event.listen(engine.sync_engine, "commit", lambda connection: active.discard(id(connection)))
    event.listen(engine.sync_engine, "rollback", lambda connection: active.discard(id(connection)))
    async def dependency():
        async with maker() as db:
            try:
                yield db
                if db.in_transaction(): await db.commit()
            except BaseException:
                await db.rollback()
                raise
    app.dependency_overrides[get_db] = dependency
    monkeypatch.setattr(database, "async_session_factory", maker)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(analyze_api, "async_session_factory", maker)
    if hasattr(solve_api, "async_session_factory"):
        monkeypatch.setattr(solve_api, "async_session_factory", maker)
    from app.limiter import limiter
    monkeypatch.setattr(limiter, "enabled", False)
    headers = {"Authorization": "Bearer " + create_access_token({"sub": "ai-admin"})}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test", headers=headers) as client:
            yield client, maker, ids, active
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_batch_missing_id_fails_before_any_inference(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    calls = []
    def respond(request):
        calls.append(request)
        return upstream(json.dumps(GOOD))
    mock_ai(monkeypatch, respond, analyze_api.suggest_service)
    response = await client.post("/api/analyze/batch", json={"question_ids": [ids["qids"][0], 999999], "apply": False})
    assert response.status_code == 404, response.text
    assert calls == []


@pytest.mark.parametrize("route", ["batch", "single", "solve"])
async def test_inference_holds_no_auth_or_input_transaction(ai_db, monkeypatch, route):
    client, maker, ids, active = ai_db
    observed = []
    def respond(request):
        observed.append(len(active))
        return upstream("Detailed solution" if route == "solve" else json.dumps(GOOD))
    service = solve_api.solve_service if route == "solve" else analyze_api.suggest_service
    mock_ai(monkeypatch, respond, service)
    response = await client.post("/api/analyze/batch", json={"question_ids": ids["qids"], "apply": False}) if route == "batch" else await client.post(f'/api/{"solve" if route == "solve" else "analyze"}/{ids["qids"][0]}')
    assert response.status_code == 200, response.text
    assert observed and all(count == 0 for count in observed), observed


@pytest.mark.parametrize("field,value", [("question_ids", [True]), ("question_ids", ["1"]), ("question_ids", [0]),
    ("question_ids", [2**63]), ("question_ids", [1, 1]), ("apply", "false"), ("unknown", 1)])
async def test_batch_strict_input_rejects_before_inference(ai_db, monkeypatch, field, value):
    client, maker, ids, active = ai_db
    calls = []
    mock_ai(monkeypatch, lambda request: (calls.append(request) or upstream(json.dumps(GOOD))), analyze_api.suggest_service)
    response = await client.post("/api/analyze/batch", json={"question_ids": ids["qids"], "apply": False, field: value})
    assert response.status_code == 422, response.text
    assert calls == []


async def test_missing_configuration_is_not_analysis_success(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    monkeypatch.setattr(analyze_api.suggest_service, "_client", LLMClient(api_key=""))
    response = await client.post(f'/api/analyze/{ids["qids"][0]}')
    assert response.status_code == 400, response.text


async def test_mid_batch_model_failure_cannot_write_partial_tags(ai_db, monkeypatch):
    from uuid import uuid4
    client, maker, ids, active = ai_db
    calls = 0
    def respond(request):
        nonlocal calls
        calls += 1
        if calls == 2: raise httpx.ReadTimeout("private source", request=request)
        return upstream(json.dumps(GOOD))
    mock_ai(monkeypatch, respond, analyze_api.suggest_service)
    response = await client.post("/api/analyze/batch", json={"question_ids": ids["qids"], "apply": True, "request_id": str(uuid4())})
    assert response.status_code == 502, response.text
    async with maker() as db:
        assert (await db.execute(select(Tag))).scalars().all() == []
