"""Smart-text confirmation must save the preview the user actually edited."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import imports as imports_api
from app.api.imports import SmartConfirmRequest, SmartParseRequest, smart_parse, smart_parse_confirm, quick_import
from app.database import Base
from app.exceptions import BadRequestError, NotFoundError
from app.models.import_record import ImportRecord
from app.models.question import Question
from app.models.question_tag import QuestionTag
from app.models.smart_text_draft import SmartTextDraft
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.user import User
from app.schemas.import_schema import QuickImportRequest
from app.services import backup_service as backup_module
from app.services import smart_parse_service as parse_module
from app.services.import_commit import build_import_question


@pytest.fixture
async def text_draft_env(tmp_path, monkeypatch):
    import app.database as database_module

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'smart-text.db'}")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with maker() as session:
        session.add(Subject(id=1, name="测试科目"))
        session.add(Tag(id=3, name="重点"))
        session.add(User(id=9, username="owner", password_hash="x", role="user"))
        session.add(User(id=10, username="other", password_hash="x", role="user"))
        await session.commit()
    monkeypatch.setattr(database_module, "async_session_factory", maker)
    monkeypatch.setattr(backup_module.backup_service, "create", AsyncMock(return_value=None))
    yield maker
    await engine.dispose()


def _owner(user_id=9):
    return User(id=user_id, username="owner", password_hash="x", role="user")


async def _single_preview(monkeypatch):
    parser = AsyncMock(return_value={
        "total_count": 1,
        "questions": [{
            "index": 1, "type": 5, "type_name": "填空题", "difficulty": 3,
            "content": "预览题", "content_full": "预览题", "options": None,
            "answer": "答案", "explanation": None, "token": "ai_1",
        }],
    })
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", parser)
    preview = (await smart_parse(SmartParseRequest(text="足够长的原始题目文本"), _owner())).data
    body = SmartConfirmRequest(
        draft_id=preview.draft_id, version=preview.version,
        questions=[preview.questions[0].model_dump()], subject_id=1,
    )
    return preview, body


@pytest.mark.asyncio
async def test_preview_issues_persistent_draft_with_stable_question_ids(text_draft_env, monkeypatch):
    parser = AsyncMock(return_value={
        "total_count": 2,
        "questions": [
            {"index": 1, "type": 5, "type_name": "填空题", "difficulty": 3,
             "content": "预览甲", "content_full": "预览甲", "options": None,
             "answer": "甲", "explanation": None, "token": "ai_1"},
            {"index": 2, "type": 5, "type_name": "填空题", "difficulty": 3,
             "content": "预览乙", "content_full": "预览乙", "options": None,
             "answer": "乙", "explanation": None, "token": "ai_2"},
        ],
    })
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", parser)

    response = await smart_parse(SmartParseRequest(text="足够长的原始题目文本"), _owner())

    assert response.data.draft_id
    assert response.data.version == 1
    assert len({q.token for q in response.data.questions}) == 2
    assert all(q.token not in {"ai_1", "ai_2"} for q in response.data.questions)
    parser.assert_awaited_once()


@pytest.mark.asyncio
async def test_confirmation_rejects_forged_or_duplicate_question_ids(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    body.questions[0].token = "forged"
    with pytest.raises(BadRequestError, match="题目标识无效"):
        await smart_parse_confirm(body, _owner())
    body.questions[0].token = preview.questions[0].token
    body.questions.append(body.questions[0].model_copy(deep=True))
    with pytest.raises(BadRequestError, match="题目标识无效"):
        await smart_parse_confirm(body, _owner())
    async with text_draft_env() as session:
        assert (await session.execute(select(Question))).scalars().all() == []


@pytest.mark.asyncio
async def test_confirmation_rejects_other_owner_stale_version_and_expiry(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    with pytest.raises(NotFoundError):
        await smart_parse_confirm(body, _owner(10))
    body.version = 2
    with pytest.raises(BadRequestError, match="版本不匹配"):
        await smart_parse_confirm(body, _owner())
    body.version = 1
    async with text_draft_env() as session:
        draft = await session.get(SmartTextDraft, preview.draft_id)
        draft.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        await session.commit()
    with pytest.raises(BadRequestError, match="过期"):
        await smart_parse_confirm(body, _owner())
    async with text_draft_env() as session:
        assert (await session.execute(select(Question))).scalars().all() == []


@pytest.mark.asyncio
async def test_same_confirmation_replays_result_but_changed_confirmation_rejected(text_draft_env, monkeypatch):
    _preview, body = await _single_preview(monkeypatch)
    first = await smart_parse_confirm(body, _owner())
    second = await smart_parse_confirm(body, _owner())
    assert first.data.import_id == second.data.import_id
    body.questions[0].content_full = "恶意修改"
    with pytest.raises(BadRequestError, match="不同内容"):
        await smart_parse_confirm(body, _owner())
    async with text_draft_env() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 1
        assert len((await session.execute(select(ImportRecord))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_concurrent_confirmation_writes_one_batch(text_draft_env, monkeypatch):
    _preview, body = await _single_preview(monkeypatch)
    results = await asyncio.gather(
        *(smart_parse_confirm(body, _owner()) for _ in range(8)),
        return_exceptions=True,
    )
    async with text_draft_env() as session:
        questions = (await session.execute(select(Question))).scalars().all()
        records = (await session.execute(select(ImportRecord))).scalars().all()
    assert len(questions) == len(records) == 1, results
    assert all(
        getattr(getattr(result, "data", None), "import_id", None) == records[0].id
        or isinstance(result, BadRequestError) and "正在确认" in str(result)
        for result in results
    ), results


@pytest.mark.asyncio
async def test_draft_is_claimed_before_backup_and_retry_does_not_backup_twice(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    entered = asyncio.Event()
    release = asyncio.Event()
    backup_calls = 0

    async def held_backup(*args, **kwargs):
        nonlocal backup_calls
        backup_calls += 1
        entered.set()
        await release.wait()
        return None

    monkeypatch.setattr(backup_module.backup_service, "create", held_backup)
    first = asyncio.create_task(smart_parse_confirm(body, _owner()))
    await asyncio.wait_for(entered.wait(), timeout=2)
    try:
        async with text_draft_env() as session:
            draft = await session.get(SmartTextDraft, preview.draft_id)
            assert draft.status == "confirming"
        with pytest.raises(BadRequestError, match="正在确认"):
            await asyncio.wait_for(smart_parse_confirm(body, _owner()), timeout=2)
        assert backup_calls == 1
    finally:
        release.set()
    first_result = await first
    replay = await smart_parse_confirm(body, _owner())
    assert first_result.data.import_id == replay.data.import_id


@pytest.mark.asyncio
async def test_confirmation_applies_selected_tags(text_draft_env, monkeypatch):
    _preview, body = await _single_preview(monkeypatch)
    body.tag_ids = [3]

    await smart_parse_confirm(body, _owner())

    async with text_draft_env() as session:
        links = (await session.execute(select(QuestionTag))).scalars().all()
    assert [(link.question_id, link.tag_id) for link in links] == [(1, 3)]


@pytest.mark.asyncio
async def test_multiselect_hash_uses_normalized_persisted_answer(text_draft_env, monkeypatch):
    _preview, body = await _single_preview(monkeypatch)
    body.questions[0].type = 2
    body.questions[0].options = ["A", "B", "C"]
    body.questions[0].answer = "A,C"

    await smart_parse_confirm(body, _owner())

    async with text_draft_env() as session:
        question = (await session.execute(select(Question))).scalar_one()
    assert question.answer == ["A", "C"]
    assert question.content_hash == Question.compute_hash(
        "预览题", 2, ["A", "B", "C"], ["A", "C"],
    )


@pytest.mark.asyncio
async def test_empty_edited_content_never_falls_back_to_preview(text_draft_env, monkeypatch):
    _preview, body = await _single_preview(monkeypatch)
    body.questions[0].content_full = "  "
    with pytest.raises(BadRequestError, match="题干不能为空"):
        await smart_parse_confirm(body, _owner())
    async with text_draft_env() as session:
        assert (await session.execute(select(Question))).scalars().all() == []


@pytest.mark.asyncio
async def test_backup_failure_releases_claim_for_safe_retry(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    monkeypatch.setattr(
        backup_module.backup_service, "create", AsyncMock(side_effect=RuntimeError("backup failed")),
    )
    with pytest.raises(RuntimeError, match="backup failed"):
        await smart_parse_confirm(body, _owner())
    async with text_draft_env() as session:
        draft = await session.get(SmartTextDraft, preview.draft_id)
        assert draft.status == "ready"
        assert draft.claim_id is None
        assert (await session.execute(select(Question))).scalars().all() == []
    monkeypatch.setattr(backup_module.backup_service, "create", AsyncMock(return_value=None))
    result = await smart_parse_confirm(body, _owner())
    assert result.data.success == 1


@pytest.mark.asyncio
async def test_expired_claim_can_be_recovered_without_old_claim_writing(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    calls = 0

    async def backup(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_entered.set()
            await release_first.wait()
        return None

    monkeypatch.setattr(backup_module.backup_service, "create", backup)
    first = asyncio.create_task(smart_parse_confirm(body, _owner()))
    await asyncio.wait_for(first_entered.wait(), timeout=2)
    async with text_draft_env() as session:
        draft = await session.get(SmartTextDraft, preview.draft_id)
        draft.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        await session.commit()
    second = await smart_parse_confirm(body, _owner())
    release_first.set()
    with pytest.raises(BadRequestError, match="租约"):
        await first
    async with text_draft_env() as session:
        questions = (await session.execute(select(Question))).scalars().all()
        records = (await session.execute(select(ImportRecord))).scalars().all()
    assert len(questions) == len(records) == 1
    assert records[0].id == second.data.import_id


@pytest.mark.asyncio
async def test_quick_import_matches_text_answer_hash_and_tags(text_draft_env):
    body = QuickImportRequest(
        questions=[{
            "index": 1, "type": 2, "difficulty": 3, "content": "同一道多选题",
            "content_full": "同一道多选题", "options": ["A", "B", "C"],
            "answer": "A,C", "explanation": None, "token": "manual",
        }],
        subject_id=1, tag_ids=[3],
    )

    await quick_import(body, _owner())

    async with text_draft_env() as session:
        question = (await session.execute(select(Question))).scalar_one()
        links = (await session.execute(select(QuestionTag))).scalars().all()
    assert question.answer == ["A", "C"]
    assert question.content_hash == Question.compute_hash(
        "同一道多选题", 2, ["A", "B", "C"], ["A", "C"],
    )
    assert [(link.question_id, link.tag_id) for link in links] == [(question.id, 3)]


@pytest.mark.asyncio
async def test_text_confirm_rejects_missing_answer_before_claim_or_backup(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    body.questions[0].answer = ""

    with pytest.raises(BadRequestError, match="答案"):
        await smart_parse_confirm(body, _owner())

    backup_module.backup_service.create.assert_not_awaited()
    async with text_draft_env() as session:
        draft = await session.get(SmartTextDraft, preview.draft_id)
        assert draft.status == "ready"
        assert (await session.execute(select(Question))).scalars().all() == []


@pytest.mark.asyncio
async def test_quick_import_rejects_missing_answer_before_backup(text_draft_env):
    body = QuickImportRequest(
        questions=[{"index": 1, "type": 5, "content": "题干", "answer": "", "token": "manual"}],
        subject_id=1,
    )

    with pytest.raises(BadRequestError, match="答案"):
        await quick_import(body, _owner())

    backup_module.backup_service.create.assert_not_awaited()
    async with text_draft_env() as session:
        assert (await session.execute(select(Question))).scalars().all() == []


def test_shared_write_rejects_separator_only_multiselect_answer():
    with pytest.raises(BadRequestError, match="答案"):
        build_import_question(
            question_type=2, subject_id=1, difficulty=3, content="多选题",
            options=["A", "B"], answer=",", explanation=None, tags=[],
        )


@pytest.mark.asyncio
async def test_text_uncertain_answer_requires_explicit_manual_review(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    async with text_draft_env() as session:
        draft = await session.get(SmartTextDraft, preview.draft_id)
        draft.questions = [{**draft.questions[0], "uncertain": True}]
        await session.commit()

    with pytest.raises(BadRequestError, match="人工核验"):
        await smart_parse_confirm(body, _owner())
    backup_module.backup_service.create.assert_not_awaited()

    body.questions[0].answer_reviewed = True
    result = await smart_parse_confirm(body, _owner())
    assert result.data.success == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("subject_id,tag_ids", [(99, [3]), (1, [99])])
async def test_quick_import_rejects_invalid_targets_without_writes(
    text_draft_env, subject_id, tag_ids,
):
    body = QuickImportRequest(
        questions=[{
            "index": 1, "type": 5, "content": "题干", "content_full": "题干",
            "answer": "答案", "token": "manual",
        }],
        subject_id=subject_id, tag_ids=tag_ids,
    )
    with pytest.raises(BadRequestError):
        await quick_import(body, _owner())
    async with text_draft_env() as session:
        assert (await session.execute(select(Question))).scalars().all() == []
        assert (await session.execute(select(ImportRecord))).scalars().all() == []


@pytest.mark.asyncio
async def test_confirm_persists_selected_edited_preview_without_second_ai_call(text_draft_env, monkeypatch):
    first = {
        "total_count": 2,
        "questions": [
            {"index": 1, "type": 5, "type_name": "填空题", "difficulty": 3,
             "content": "原题甲", "content_full": "原题甲", "options": None,
             "answer": "甲", "explanation": None, "token": "ai_1"},
            {"index": 2, "type": 5, "type_name": "填空题", "difficulty": 3,
             "content": "原题乙", "content_full": "原题乙", "options": None,
             "answer": "乙", "explanation": None, "token": "ai_2"},
        ],
    }
    changed = {"total_count": 1, "questions": [
        {"index": 1, "type": 5, "type_name": "填空题", "difficulty": 3,
         "content": "AI 重排后的错题", "content_full": "AI 重排后的错题",
         "options": None, "answer": "错", "explanation": None, "token": "ai_1"},
    ]}
    parser = AsyncMock(side_effect=[first, changed])
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", parser)

    preview = (await smart_parse(SmartParseRequest(text="足够长的原始题目文本"), _owner())).data
    selected = preview.questions[1].model_dump()
    selected["content"] = selected["content_full"] = "用户改过的乙题"
    selected["answer"] = "人工答案"
    body = SmartConfirmRequest(
        draft_id=preview.draft_id, version=preview.version,
        questions=[selected], subject_id=1,
    )

    result = await smart_parse_confirm(body, _owner())

    async with text_draft_env() as session:
        questions = (await session.execute(select(Question))).scalars().all()
        records = (await session.execute(select(ImportRecord))).scalars().all()
    assert [(q.content, q.answer) for q in questions] == [("用户改过的乙题", "人工答案")]
    assert len(records) == 1
    assert records[0].smart_text_draft_id == preview.draft_id
    assert result.data.success == 1
    parser.assert_awaited_once()
