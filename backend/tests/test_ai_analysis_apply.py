"""AI-03 application is versioned, atomic and replayable across real connections."""
import asyncio
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from app.api import analyze as analyze_api
from app.models.question import Question
from app.models.question_tag import QuestionTag
from app.models.tag import Tag
from app.models.user import User
from app.services.cache_service import CACHE_TAG_LIST, cache
from app.services.embedding_service import embedding_service
from tests.test_ai_analysis_contract import ai_db, mock_ai, upstream, GOOD


def body(qids, key=None):
    return {"question_ids": qids, "apply": True, "request_id": key or str(uuid4())}


async def tag_rows(maker):
    async with maker() as db:
        return [(row.id, row.name) for row in (await db.execute(select(Tag.id, Tag.name).order_by(Tag.id))).all()]


async def test_completed_request_replays_original_receipt_without_inference_or_version_bump(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    calls = []
    import json
    mock_ai(monkeypatch, lambda request: (calls.append(request) or upstream(json.dumps(GOOD))), analyze_api.suggest_service)
    payload = body(ids["qids"])
    first = await client.post("/api/analyze/batch", json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["request_id"] == payload["request_id"]
    async with maker() as db:
        versions = (await db.execute(select(Question.image_revision).order_by(Question.id))).scalars().all()
    replay = await client.post("/api/analyze/batch", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"] == first.json()["data"]
    assert len(calls) == 2
    async with maker() as db:
        assert (await db.execute(select(Question.image_revision).order_by(Question.id))).scalars().all() == versions


@pytest.mark.parametrize("change", ["edit", "delete", "tags", "revoke"])
async def test_changes_during_inference_reject_entire_application(ai_db, monkeypatch, change):
    client, maker, ids, active = ai_db
    calls = 0
    import json
    async def respond(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            async with maker() as db:
                if change == "edit": await db.execute(update(Question).where(Question.id == ids["qids"][0]).values(content="Edited during AI"))
                elif change == "delete": await db.delete(await db.get(Question, ids["qids"][0]))
                elif change == "revoke": await db.execute(update(User).where(User.id == ids["admin"]).values(role="user"))
                else:
                    tag = Tag(name="A human tag")
                    db.add(tag); await db.flush()
                    db.add(QuestionTag(question_id=ids["qids"][0], tag_id=tag.id))
                await db.commit()
        return upstream(json.dumps(GOOD))
    mock_ai(monkeypatch, respond, analyze_api.suggest_service)
    response = await client.post("/api/analyze/batch", json=body(ids["qids"]))
    assert response.status_code == (403 if change == "revoke" else 409), response.text
    if change != "revoke":
        assert response.json()["data"]["retryable"] is False
    assert [name for _, name in await tag_rows(maker)] == (["A human tag"] if change == "tags" else [])


async def test_same_key_different_batch_cannot_apply_or_infer(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    calls = []
    import json
    mock_ai(monkeypatch, lambda request: (calls.append(request) or upstream(json.dumps(GOOD))), analyze_api.suggest_service)
    key = str(uuid4())
    first = await client.post("/api/analyze/batch", json=body([ids["qids"][0]], key))
    assert first.status_code == 200, first.text
    second = await client.post("/api/analyze/batch", json=body([ids["qids"][1]], key))
    assert second.status_code == 409, second.text
    assert len(calls) == 1


async def test_same_key_in_flight_conflicts_without_a_second_ai_call(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0
    import json
    async def respond(request):
        nonlocal calls
        calls += 1; entered.set()
        await release.wait()
        return upstream(json.dumps(GOOD))
    mock_ai(monkeypatch, respond, analyze_api.suggest_service)
    payload = body([ids["qids"][0]])
    first = asyncio.create_task(client.post("/api/analyze/batch", json=payload))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = await asyncio.wait_for(client.post("/api/analyze/batch", json=payload), 1)
        assert second.status_code == 409, second.text
        assert second.json()["data"]["retryable"] is True
        assert calls == 1
    finally:
        release.set()
        result = await first
    assert result.status_code == 200, result.text


async def test_two_batches_share_one_new_tag_and_preserve_subjects(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    import json
    mock_ai(monkeypatch, lambda request: upstream(json.dumps(GOOD)), analyze_api.suggest_service)
    responses = await asyncio.gather(*(client.post("/api/analyze/batch", json=body([qid])) for qid in ids["qids"]))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert [name for _, name in await tag_rows(maker)] == ["共用标签"]
    async with maker() as db:
        assert len((await db.execute(select(QuestionTag))).scalars().all()) == 2
        assert (await db.execute(select(Question.subject_id))).scalars().all() == [ids["subject"]] * 2
    assert all(r.json()["data"]["applied_subjects"] == 0 for r in responses)


async def test_failure_halfway_through_application_rolls_back_all_tags(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    import json
    calls = 0
    def respond(request):
        nonlocal calls
        calls += 1
        return upstream(json.dumps({**GOOD, "suggested_tags": ["first" if calls == 1 else "fail-second"]}))
    def fail_second(connection, cursor, statement, parameters, context, many):
        if "INSERT INTO tags" in statement and "fail-second" in parameters:
            raise RuntimeError("controlled apply failure")
    mock_ai(monkeypatch, respond, analyze_api.suggest_service)
    engine = maker.kw["bind"]
    event.listen(engine.sync_engine, "before_cursor_execute", fail_second)
    try:
        response = await client.post("/api/analyze/batch", json=body(ids["qids"]))
        assert response.status_code == 500, response.text
        assert await tag_rows(maker) == []
        async with maker() as db:
            assert (await db.execute(select(Question.image_revision))).scalars().all() == [0, 0]
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", fail_second)


async def test_commit_failure_does_not_publish_cache_or_partial_writes(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    import json
    mock_ai(monkeypatch, lambda request: upstream(json.dumps(GOOD)), analyze_api.suggest_service)
    sentinel = [{"id": 999, "name": "cached"}]
    cache.set(CACHE_TAG_LIST, sentinel)
    initial = embedding_service.search_version
    def fail_apply_commit(db):
        if any(isinstance(obj, Question) for obj in db.dirty):
            assert cache.get(CACHE_TAG_LIST) == sentinel
            assert embedding_service.search_version == initial
            raise RuntimeError("controlled commit failure")
    event.listen(Session, "before_commit", fail_apply_commit)
    try:
        response = await client.post("/api/analyze/batch", json=body(ids["qids"]))
        assert response.status_code == 500, response.text
        assert await tag_rows(maker) == []
        assert cache.get(CACHE_TAG_LIST) == sentinel
        assert embedding_service.search_version == initial
    finally:
        event.remove(Session, "before_commit", fail_apply_commit)
        cache.clear()


async def test_commit_invalidates_metadata_and_semantic_generation(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    import json
    mock_ai(monkeypatch, lambda request: upstream(json.dumps(GOOD)), analyze_api.suggest_service)
    cache.set(CACHE_TAG_LIST, ["old"])
    initial = embedding_service.search_version
    try:
        response = await client.post("/api/analyze/batch", json=body(ids["qids"]))
        assert response.status_code == 200, response.text
        assert cache.get(CACHE_TAG_LIST) is None
        assert embedding_service.search_version != initial
    finally:
        cache.clear()


async def test_response_failure_after_commit_replays_without_compensation(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    import json
    calls = []
    mock_ai(monkeypatch, lambda request: (calls.append(request) or upstream(json.dumps(GOOD))), analyze_api.suggest_service)
    original = maker.class_.commit
    failed = False
    async def commit(db):
        nonlocal failed
        applying = any(isinstance(obj, Question) for obj in db.dirty)
        await original(db)
        if applying and not failed:
            failed = True
            raise RuntimeError("controlled lost response after successful commit")
    monkeypatch.setattr(maker.class_, "commit", commit)
    payload = body(ids["qids"])
    first = await client.post("/api/analyze/batch", json=payload)
    assert first.status_code == 500, first.text
    assert await tag_rows(maker)
    replay = await client.post("/api/analyze/batch", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["applied_tags"] == 2
    assert len(calls) == 2


async def test_failed_inference_can_retry_original_key_without_partial_application(ai_db, monkeypatch):
    client, maker, ids, active = ai_db
    import json
    broken = True
    def respond(request):
        if broken: raise httpx.ConnectError("controlled failure", request=request)
        return upstream(json.dumps(GOOD))
    mock_ai(monkeypatch, respond, analyze_api.suggest_service)
    payload = body(ids["qids"])
    first = await client.post("/api/analyze/batch", json=payload)
    assert first.status_code == 502, first.text
    assert await tag_rows(maker) == []
    broken = False
    second = await client.post("/api/analyze/batch", json=payload)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["request_id"] == payload["request_id"]


@pytest.mark.parametrize("scenario", ["expired", "lease_recovery", "claim_replaced", "ready_retry", "corrupt_receipt"])
async def test_persistent_analysis_lifecycle(ai_db, monkeypatch, scenario):
    from datetime import timedelta
    from app.models.analysis_draft import AnalysisDraft
    from app.services.image_lifecycle import now
    from app.schemas.analysis import BatchAnalyzeRequest, AnalyzeResult
    from app.dependencies import AIIdentity
    from app.exceptions import AnalysisConflictError
    import json
    client, maker, ids, active = ai_db
    calls = []
    mock_ai(monkeypatch, lambda request: (calls.append(request) or upstream(json.dumps(GOOD))), analyze_api.suggest_service)
    payload = body(ids["qids"])
    request = BatchAnalyzeRequest.model_validate(payload)
    identity = AIIdentity(ids["admin"], "ai-admin", "admin")
    service = analyze_api.analysis_service
    _, snapshots, claim = await service._claim(maker, identity, request)
    if scenario == "ready_retry":
        await service._ready(maker, identity, request, claim,
            [AnalyzeResult(question_id=qid, **GOOD) for qid in ids["qids"]])
    else:
        async with maker() as db:
            row = (await db.execute(select(AnalysisDraft))).scalar_one()
            if scenario == "expired": row.expires_at = now() - timedelta(seconds=1)
            elif scenario == "lease_recovery": row.lease_until = now() - timedelta(seconds=1)
            elif scenario == "claim_replaced": row.claim_token = str(uuid4())
            else:
                row.status = "applied"
                row.receipt = {"results": [{"question_id": 999, **GOOD}], "applied_tags": 1,
                               "applied_subjects": 0, "request_id": str(uuid4())}
            await db.commit()
    if scenario == "claim_replaced":
        with pytest.raises(AnalysisConflictError):
            await service._ready(maker, identity, request, claim,
                [AnalyzeResult(question_id=qid, **GOOD) for qid in ids["qids"]])
        assert await tag_rows(maker) == []
        return
    response = await client.post("/api/analyze/batch", json=payload)
    if scenario in ("expired", "corrupt_receipt"):
        assert response.status_code == 409, response.text
        assert calls == []
        assert await tag_rows(maker) == []
    else:
        assert response.status_code == 200, response.text
        assert len(calls) == (2 if scenario == "lease_recovery" else 0)
        assert response.json()["data"]["applied_tags"] == 2


async def test_whole_batch_deadline_reports_502_and_can_retry(ai_db, monkeypatch):
    import app.services.analysis_service as module
    import json
    client, maker, ids, active = ai_db
    slow_mode = True
    async def slow(request):
        if slow_mode:
            await asyncio.sleep(1)
        return upstream(json.dumps(GOOD))
    monkeypatch.setattr(module, "BATCH_TIMEOUT_SECONDS", 0.01)
    mock_ai(monkeypatch, slow, analyze_api.suggest_service)
    payload = body(ids["qids"])
    response = await client.post("/api/analyze/batch", json=payload)
    assert response.status_code == 502, response.text
    assert await tag_rows(maker) == []
    monkeypatch.setattr(module, "BATCH_TIMEOUT_SECONDS", 120)
    slow_mode = False
    retry = await client.post("/api/analyze/batch", json=payload)
    assert retry.status_code == 200, retry.text
