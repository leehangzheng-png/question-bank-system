"""AI-01: search behavior through HTTP, with only the external API simulated."""
import asyncio
import json
import httpx
import pytest
from pydantic import SecretStr

import app.api.semantic_search as search_api
import app.api.questions as questions_api
from app.config import settings
from app.services.embedding_service import EmbeddingService
from tests.conftest import create_test_question, create_test_subject


@pytest.fixture
def embedding_upstream(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", SecretStr("test-only-embedding-key"))
    monkeypatch.setattr(settings, "EMBEDDING_API_BASE", "https://embedding.test")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "test-model-one")
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSIONS", 2)
    monkeypatch.setattr(settings, "SQLITE_PATH", str(tmp_path / "source.db"))
    service = EmbeddingService()
    monkeypatch.setattr(search_api, "embedding_service", service)
    monkeypatch.setattr(questions_api, "embedding_service", service, raising=False)
    monkeypatch.setattr(questions_api.assets.image_service, "_upload_root", tmp_path)
    upstream = {"fail": set(), "vectors": {}}
    real_client = httpx.AsyncClient

    async def respond(request):
        assert request.url.host == "embedding.test"
        body = json.loads(request.content)
        if any(text in upstream["fail"] for text in body["input"]):
            return httpx.Response(503, json={"error": "test-only failure"})
        vectors = upstream["vectors"]
        data = [
            {"index": i, "embedding": vectors.get((body["model"], text), vectors.get(text, [1.0, 0.0]))}
            for i, text in enumerate(body["input"])
        ]
        pause = upstream.get("pause")
        if pause and pause[0] in body["input"]:
            upstream.pop("pause")
            pause[1].set()
            await asyncio.wait_for(pause[2].wait(), timeout=5)
        switch = upstream.get("switch_model_on")
        if switch and switch[0] in body["input"]:
            upstream.pop("switch_model_on")
            settings.EMBEDDING_MODEL = switch[1]
        return httpx.Response(200, json={"data": data})

    def external_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(respond)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", external_client)
    upstream["service"] = service
    return upstream


async def search(client, headers, query="target", **filters):
    response = await client.post("/api/semantic-search/", headers=headers,
                                 json={"query": query, "top_k": 100, **filters})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_editing_question_changes_semantic_results(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="before", headers=auth_headers)
    embedding_upstream["vectors"].update({"target": [1.0, 0.0], "before A": [1.0, 0.0], "after A": [0.0, 1.0]})
    assert [item["question_id"] for item in (await search(client, auth_headers))["data"]] == [question["id"]]
    edited = await client.put(f'/api/questions/{question["id"]}', headers=auth_headers, json={"content": "after"})
    assert edited.status_code == 200, edited.text
    assert (await search(client, auth_headers))["data"] == []


@pytest.mark.asyncio
async def test_model_switch_does_not_reuse_question_vectors(client, auth_headers, embedding_upstream, monkeypatch):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="same", headers=auth_headers)
    embedding_upstream["vectors"].update({
        "target": [1.0, 0.0],
        ("test-model-one", "same A"): [1.0, 0.0],
        ("test-model-two", "same A"): [0.0, 1.0],
    })
    assert [row["question_id"] for row in (await search(client, auth_headers))["data"]] == [question["id"]]
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "test-model-two")
    assert (await search(client, auth_headers))["data"] == []


@pytest.mark.asyncio
async def test_partial_upstream_failure_uses_one_keyword_scale(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    first = await create_test_question(client, subject["id"], content="target alpha", headers=auth_headers)
    embedding_upstream["vectors"].update({"target": [0.6, 0.8], "target alpha A": [1.0, 0.0]})
    assert (await search(client, auth_headers))["data"][0]["score"] == 0.6
    second = await create_test_question(client, subject["id"], content="target beta", headers=auth_headers)
    embedding_upstream["fail"].add("target beta A")
    response = await search(client, auth_headers)
    assert {row["question_id"]: row["score"] for row in response["data"]} == {first["id"]: 1.0, second["id"]: 1.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["update", "delete", "batch-delete"])
async def test_question_writes_evict_preexisting_vectors(client, auth_headers, embedding_upstream, action):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="same", headers=auth_headers)
    service = embedding_upstream["service"]
    assert await service.embed_questions([(question["id"], "same A")]) == {question["id"]: [1.0, 0.0]}
    embedding_upstream["vectors"]["same A"] = [0.0, 1.0]
    if action == "update":
        response = await client.put(f'/api/questions/{question["id"]}', headers=auth_headers, json={"difficulty": 4})
    elif action == "delete":
        response = await client.delete(f'/api/questions/{question["id"]}', headers=auth_headers)
    else:
        response = await client.post("/api/questions/batch-delete", headers=auth_headers, json={"ids": [question["id"]]})
    assert response.status_code == 200, response.text
    # A service caller retaining an ID must not receive an evicted vector.
    assert await service.embed_questions([(question["id"], "same A")]) == {question["id"]: [0.0, 1.0]}


@pytest.mark.asyncio
async def test_late_embedding_cannot_repopulate_invalidated_cache(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="same", headers=auth_headers)
    entered, release = asyncio.Event(), asyncio.Event()
    embedding_upstream["pause"] = ("same A", entered, release)
    task = asyncio.create_task(embedding_upstream["service"].embed_questions([(question["id"], "same A")]))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        response = await client.put(f'/api/questions/{question["id"]}', headers=auth_headers, json={"difficulty": 4})
        assert response.status_code == 200, response.text
        embedding_upstream["vectors"]["same A"] = [0.0, 1.0]
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=5)
    assert (await search(client, auth_headers))["data"] == []


@pytest.mark.asyncio
async def test_model_drift_during_search_falls_back_as_one_group(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="target", headers=auth_headers)
    embedding_upstream["vectors"][("test-model-two", "target A")] = [0.0, 1.0]
    embedding_upstream["switch_model_on"] = ("target", "test-model-two")
    response = await search(client, auth_headers)
    assert [(row["question_id"], row["score"]) for row in response["data"]] == [(question["id"], 1.0)]


@pytest.mark.asyncio
async def test_equal_scores_are_ordered_by_id_independent_of_edit_time(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    first = await create_test_question(client, subject["id"], content="first", headers=auth_headers)
    second = await create_test_question(client, subject["id"], content="second", headers=auth_headers)
    response = await client.put(f'/api/questions/{first["id"]}', headers=auth_headers, json={"difficulty": 4})
    assert response.status_code == 200, response.text
    assert [row["question_id"] for row in (await search(client, auth_headers))["data"]] == [second["id"], first["id"]]


@pytest.mark.asyncio
async def test_unchanged_text_and_model_can_reuse_a_valid_vector(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="warm target", headers=auth_headers)
    embedding_upstream["vectors"].update({"target": [0.6, 0.8], "warm target A": [1.0, 0.0]})
    assert (await search(client, auth_headers))["data"][0]["score"] == 0.6
    embedding_upstream["fail"].add("warm target A")
    assert [(row["question_id"], row["score"]) for row in (await search(client, auth_headers))["data"]] == [(question["id"], 0.6)]


@pytest.mark.asyncio
async def test_answer_edits_change_the_embedded_question_text(client, auth_headers, embedding_upstream):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="stem", type=4, options=None, answer="before", headers=auth_headers)
    embedding_upstream["vectors"].update({"stem before": [1.0, 0.0], "stem after": [0.0, 1.0]})
    assert [row["question_id"] for row in (await search(client, auth_headers))["data"]] == [question["id"]]
    edited = await client.put(f'/api/questions/{question["id"]}', headers=auth_headers, json={"answer": "after"})
    assert edited.status_code == 200, edited.text
    assert (await search(client, auth_headers))["data"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["query", "candidates", "unconfigured"])
async def test_search_retains_keyword_results_when_vectors_are_unavailable(client, auth_headers, embedding_upstream, monkeypatch, failure):
    subject = await create_test_subject(client, headers=auth_headers)
    matching = await create_test_question(client, subject["id"], content="target present", headers=auth_headers)
    await create_test_question(client, subject["id"], content="unrelated", headers=auth_headers)
    if failure == "query":
        embedding_upstream["fail"].add("target")
    elif failure == "candidates":
        embedding_upstream["fail"].add("target present A")
    else:
        monkeypatch.setattr(settings, "EMBEDDING_API_KEY", SecretStr(""))
        monkeypatch.setattr(search_api, "embedding_service", EmbeddingService())
    assert [(row["question_id"], row["score"]) for row in (await search(client, auth_headers))["data"]] == [(matching["id"], 1.0)]


@pytest.mark.asyncio
async def test_vector_scoring_recovers_after_a_partial_failure(client, auth_headers, embedding_upstream, monkeypatch):
    subject = await create_test_subject(client, headers=auth_headers)
    first = await create_test_question(client, subject["id"], content="target alpha", headers=auth_headers)
    embedding_upstream["vectors"].update({"target": [0.6, 0.8], "target alpha A": [1.0, 0.0], "target beta A": [1.0, 0.0]})
    await search(client, auth_headers)
    second = await create_test_question(client, subject["id"], content="target beta", headers=auth_headers)
    embedding_upstream["fail"].add("target beta A")
    assert {row["score"] for row in (await search(client, auth_headers))["data"]} == {1.0}
    embedding_upstream["fail"].clear()
    # AI-02 deliberately bounds repeated failing calls with a shared cooldown.
    import app.services.embedding_index as index_module
    current_time = index_module._time
    monkeypatch.setattr(index_module, "_time", lambda: current_time() + 31)
    assert {row["question_id"]: row["score"] for row in (await search(client, auth_headers))["data"]} == {first["id"]: 0.6, second["id"]: 0.6}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["update", "delete", "batch-delete"])
async def test_write_while_query_is_pending_prevents_late_cache_fill(client, auth_headers, embedding_upstream, action):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject["id"], content="same", headers=auth_headers)
    entered, release = asyncio.Event(), asyncio.Event()
    embedding_upstream["pause"] = ("target", entered, release)
    task = asyncio.create_task(search(client, auth_headers))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        if action == "update":
            response = await client.put(f'/api/questions/{question["id"]}', headers=auth_headers, json={"difficulty": 4})
        elif action == "delete":
            response = await client.delete(f'/api/questions/{question["id"]}', headers=auth_headers)
        else:
            response = await client.post("/api/questions/batch-delete", headers=auth_headers, json={"ids": [question["id"]]})
        assert response.status_code == 200, response.text
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=5)
    embedding_upstream["vectors"]["same A"] = [0.0, 1.0]
    assert await embedding_upstream["service"].embed_questions([(question["id"], "same A")]) == {question["id"]: [0.0, 1.0]}
