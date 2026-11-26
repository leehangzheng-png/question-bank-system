"""File review edits must reach persisted questions through the HTTP boundary."""
import json

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api import imports as imports_api
from app.models.question import Question
from app.models.import_record import ImportRecord
from app.models.tag import Tag
from app.exceptions import BadRequestError
from app.schemas.import_schema import QuickImportQuestion
from app.services.parsers.base_parser import ParsedQuestion
from tests.image_fixtures import make_image
from tests.test_import_image_integrity import import_env  # noqa: F401


@pytest.mark.asyncio
async def test_file_review_http_persists_all_edited_fields(import_env, tmp_path, monkeypatch):
    service, maker, subject_id, _, _ = import_env
    original = [{"type": 5, "content": "原始题目", "answer": "原始答案"}]
    source = tmp_path / "review.json"
    source.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    preview = await service.preview(source, "json")
    token = preview["items"][0]["token"]
    edit = {"token": token, "index": 1, "type": 2, "difficulty": 4,
            "content_full": "修正正文末尾保留", "content": "修正正文末尾保留",
            "options": ["第一项", "第二项", "第三项"], "answer": "A,C",
            "explanation": "修正解析末尾保留", "answer_reviewed": True}
    app = FastAPI()
    app.include_router(imports_api.router)
    app.dependency_overrides[imports_api.get_admin_user] = lambda: object()
    monkeypatch.setattr(imports_api, "import_service", service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/confirm", files={"file": ("review.json", source.read_bytes(), "application/json")},
                                     data={"selected_tokens": json.dumps([token]), "format": "json",
                                           "source_fingerprint": preview["source_fingerprint"],
                                           "subject_id": str(subject_id), "edited_questions": json.dumps([edit])})
    assert response.status_code == 200, response.text
    async with maker() as session:
        question = (await session.execute(select(Question))).scalar_one()
        assert (question.type, question.difficulty, question.content, question.options,
                question.answer, question.explanation) == (
                    2, 4, edit["content_full"], edit["options"], ["A", "C"], edit["explanation"])


def review_edit(**changes):
    return QuickImportQuestion(**({"index": 1, "token": "row_1", "type": 5, "difficulty": 3,
                                  "content": "修正正文", "content_full": "修正正文", "answer": "修正答案"} | changes))


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "duplicate", "foreign", "blank", "unknown", "unreviewed", "bad-choice", "bad-image", "bad-marker", "empty-option", "bad-subject", "bad-tag", "changed-source"])
async def test_invalid_file_review_has_zero_writes(import_env, tmp_path, case):
    import app.services.import_service as module
    service, maker, subject, uploads, set_questions = import_env
    set_questions([ParsedQuestion(type=5, subject_id=None, content="原题", answer="未知" if case == "unreviewed" else "原答案", row_index=1)])
    source = tmp_path / "fixture.docx"
    preview = await service.preview(source, "docx")
    edit = review_edit()
    edits = [edit]
    if case == "missing": edits = []
    if case == "duplicate": edits = [edit, edit]
    if case == "foreign": edits = [review_edit(token="row_99")]
    if case == "blank": edits = [review_edit(content_full="  ")]
    if case == "unknown": edits = [review_edit(answer="")]
    if case == "bad-choice": edits = [review_edit(type=1, options=["一", "二"], answer="C")]
    if case == "bad-image": edits = [review_edit(answer="答案 {{img:0}}")]
    if case == "bad-marker": edits = [review_edit(explanation="解析 {{img:-1}}")]
    if case == "empty-option": edits = [review_edit(type=1, options=["一", " "], answer="A")]
    if case == "changed-source": source.write_bytes(b"changed source")
    with pytest.raises(BadRequestError):
        await service.confirm(source, "docx", ["row_1"], subject_id=999 if case == "bad-subject" else subject,
                              tag_ids=[999] if case == "bad-tag" else [],
                              expected_source_fingerprint=preview["source_fingerprint"], edited_questions=edits)
    module.backup_service.create.assert_not_awaited()
    async with maker() as session:
        assert not (await session.execute(select(Question))).scalars().all()
        assert not (await session.execute(select(ImportRecord))).scalars().all()
    assert not uploads.exists() or not list(uploads.rglob("*.*"))


@pytest.mark.asyncio
async def test_review_preserves_source_images_and_selected_row_with_tags(import_env, tmp_path):
    service, maker, subject, uploads, set_questions = import_env
    original_image = make_image()
    set_questions([ParsedQuestion(type=5, subject_id=None, content="未知答案原题 {{img:0}}", answer="", row_index=1, images=[original_image]),
                   ParsedQuestion(type=5, subject_id=None, content="不选的第二题", answer="第二答案", row_index=2)])
    async with maker() as session:
        tag = Tag(name="复核标签")
        session.add(tag)
        await session.commit()
        tag_id = tag.id
    source = tmp_path / "fixture.docx"
    preview = await service.preview(source, "docx")
    item = preview["items"][0]
    assert item["uncertain"]
    assert item["image_urls"][0].startswith("data:image/png;base64,")
    assert item["image_error"] is None
    edit = review_edit(answer="补全答案 {{img:0}}", answer_reviewed=True, explanation="图从题干调整到答案")
    result = await service.confirm(source, "docx", ["row_1"], subject_id=subject, tag_ids=[tag_id],
                                   expected_source_fingerprint=preview["source_fingerprint"], edited_questions=[edit])
    assert result["success"] == 1
    async with maker() as session:
        from sqlalchemy.orm import selectinload
        q = (await session.execute(select(Question).options(selectinload(Question.tags)))).scalar_one()
        assert q.content == edit.content_full and q.answer == edit.answer
        assert [t.id for t in q.tags] == [tag_id]
        assert (uploads / q.images[0]).read_bytes() == original_image


@pytest.mark.asyncio
async def test_duplicate_detection_uses_reviewed_content(import_env, tmp_path):
    service, maker, subject, _, set_questions = import_env
    set_questions([ParsedQuestion(type=5, subject_id=None, content="原题", answer="原答案", row_index=1)])
    source = tmp_path / "fixture.docx"
    preview = await service.preview(source, "docx")
    first = await service.confirm(source, "docx", ["row_1"], subject_id=subject)
    assert first["success"] == 1
    revised = await service.confirm(source, "docx", ["row_1"], subject_id=subject,
        expected_source_fingerprint=preview["source_fingerprint"], edited_questions=[review_edit()])
    assert revised["success"] == 1 and revised["duplicates_skipped"] == 0
    repeated = await service.confirm(source, "docx", ["row_1"], subject_id=subject,
        expected_source_fingerprint=preview["source_fingerprint"], edited_questions=[review_edit()])
    assert repeated["success"] == 0 and repeated["duplicates_skipped"] == 1
    async with maker() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("options,answer", [(["甲,乙", "甲", "乙", "丙"], ["甲,乙", "丙"]),
                                           (["1/2", "3/4", "1"], ["1/2", "3/4"])])
async def test_original_multi_answer_array_persists_without_separator_loss(import_env, tmp_path, options, answer):
    service, maker, subject, _, set_questions = import_env
    set_questions([ParsedQuestion(type=2, subject_id=subject, content="边界题", options=options, answer=answer, row_index=1)])
    source = tmp_path / "fixture.docx"
    preview = await service.preview(source, "docx")
    edit = review_edit(type=2, options=options, answer=answer)
    result = await service.confirm(source, "docx", ["row_1"], subject_id=subject,
        expected_source_fingerprint=preview["source_fingerprint"], edited_questions=[edit])
    assert result["success"] == 1
    async with maker() as session:
        q = (await session.execute(select(Question))).scalar_one()
        assert q.answer == answer
