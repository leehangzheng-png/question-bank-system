"""Real HTTP responses shared with frontend contract and browser regressions."""
import json
import os
from datetime import datetime
from pathlib import Path
from contextlib import asynccontextmanager

from app.models.import_record import ImportRecord
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag


async def test_ui_response_fixture(client, db_session, auth_headers, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr("app.services.import_service.async_session_factory", session)
    async def read(url):
        response = await client.get(url, headers=auth_headers)
        assert response.status_code == 200, response.text
        return response.json()

    empty = await read("/api/imports/history")
    stamp = datetime(2026, 10, 20, 12, 0)
    subject = Subject(id=1, name="契约科目")
    tag = Tag(id=1, name="契约标签", created_at=stamp)
    db_session.add_all([subject, tag])
    await db_session.flush()
    db_session.add_all([
        Question(id=1, type=3, subject_id=1, content="判断题响应契约", answer=False,
                 answer_status="confirmed", difficulty=3, options=None, explanation=None,
                 images=None, tags=[tag], created_at=stamp, updated_at=stamp),
        ImportRecord(id=1, filename="旧记录.csv", format="csv", total_count=1,
                     success_count=1, fail_count=0, created_at=stamp),
        ImportRecord(id=2, filename="原始试题.csv", format="csv", total_count=3,
                     success_count=1, fail_count=1, owner_id=1, backup_id=81,
                     source_kind="file", source_digest="ab" * 32, duplicates_skipped=1,
                     errors=[{"row": 4, "reason": "题目内容为空"}], created_at=stamp),
    ])
    await db_session.flush()
    actual = {
        "emptyHistory": empty,
        "history": await read("/api/imports/history"),
        "questions": await read("/api/questions/?page=1&page_size=10"),
        "detail": await read("/api/questions/1"),
    }
    assert actual["emptyHistory"]["data"] == []
    assert [row["id"] for row in actual["history"]["data"]] == [2, 1]
    assert actual["questions"]["data"]["items"][0]["tag_names"] == ["契约标签"]
    assert actual["detail"]["data"]["answer"] is False
    target = Path(__file__).resolve().parents[2] / "frontend/tests/fixtures/ui-responses.json"
    if os.environ.get("UPDATE_UI_RESPONSE_FIXTURES") == "1":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(actual, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert actual == json.loads(target.read_text(encoding="utf-8"))
