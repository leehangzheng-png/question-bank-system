"""智能文档确认时数据库提交与永久图片的一致性回归。"""

from __future__ import annotations

import asyncio
import io
import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import fitz
from tests.image_fixtures import make_image

import pytest
from docx import Document
from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import imports as imports_api
from app.api.imports import (
    SmartDocConfirmRequest, smart_doc_confirm, smart_doc_import,
    cancel_smart_doc_import, get_smart_doc_status,
)
from app.config import settings
from app.exceptions import BadRequestError
from app.database import Base
from app.models.import_record import ImportRecord
from app.models.smart_doc_session import SmartDocSession
from app.models.question import Question
from app.models.question_tag import QuestionTag
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.user import User
from app.services import backup_service as backup_module
from app.services import image_service as image_module
from app.services import smart_doc_parser as parser_module
from app.services import smart_parse_service as parse_module


PNG = make_image()


def _valid_upload_bytes(format: str = "docx") -> bytes:
    """上传边界测试使用真实容器；解析器仍由各测试单独模拟。"""
    if format == "pdf":
        document = fitz.open()
        document.new_page()
        content = document.tobytes()
        document.close()
        return content
    stream = io.BytesIO()
    Document().save(stream)
    return stream.getvalue()


@pytest.fixture
async def smart_doc_env(tmp_path, monkeypatch):
    import app.database as database_module

    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    monkeypatch.setattr(image_module.image_service, "_upload_root", upload_root)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'smart-doc.db'}")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with maker() as session:
        session.add(Subject(id=1, name="测试科目"))
        session.add(Tag(id=3, name="重点"))
        session.add(User(id=9, username="owner", password_hash="x", role="user"))
        await session.commit()
    monkeypatch.setattr(database_module, "async_session_factory", maker)
    monkeypatch.setattr(backup_module.backup_service, "create", AsyncMock(return_value=None))

    async def prepare_session(session_id: str, *, with_image: bool = True):
        temp_dir = upload_root / "smart_doc" / session_id
        temp_dir.mkdir(parents=True)
        if with_image:
            (temp_dir / "img_0.png").write_bytes(PNG)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        async with maker() as session:
            session.add(SmartDocSession(
                id=session_id, user_id=9, status="ready", created_at=now,
                expires_at=now + timedelta(minutes=30), image_urls=[], image_count=0,
                questions=[{
                "type": 5,
                "difficulty": 3,
                "content_full": "有图题 {{img:0}}" if with_image else "无图题",
                "options": None,
                "answer": "A",
                "explanation": None,
                }],
            ))
            await session.commit()

    yield maker, upload_root, prepare_session
    imports_api._smart_doc_sessions.clear()
    await engine.dispose()


def _confirm_body(session_id: str) -> SmartDocConfirmRequest:
    return SmartDocConfirmRequest(session_id=session_id, selected_indices=[1], subject_id=1)


def _owner() -> User:
    return User(id=9, username="owner", password_hash="x", role="user")


@pytest.mark.asyncio
async def test_smart_doc_matches_text_answer_hash_and_tags(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("same-write-contract", with_image=False)
    async with maker() as session:
        draft = await session.get(SmartDocSession, "same-write-contract")
        draft.questions = [{
            "type": 2, "difficulty": 3, "content_full": "同一道多选题",
            "options": ["A", "B", "C"], "answer": "A,C", "explanation": None,
        }]
        await session.commit()

    await smart_doc_confirm(SmartDocConfirmRequest(
        session_id="same-write-contract", selected_indices=[1], subject_id=1, tag_ids=[3],
    ), _owner())

    async with maker() as session:
        question = (await session.execute(select(Question))).scalar_one()
        links = (await session.execute(select(QuestionTag))).scalars().all()
    assert question.answer == ["A", "C"]
    assert question.content_hash == Question.compute_hash(
        "同一道多选题", 2, ["A", "B", "C"], ["A", "C"],
    )
    assert [(link.question_id, link.tag_id) for link in links] == [(question.id, 3)]


@pytest.mark.asyncio
async def test_smart_doc_rejects_missing_answer_before_claim_or_backup(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("missing-answer", with_image=False)
    async with maker() as session:
        draft = await session.get(SmartDocSession, "missing-answer")
        draft.questions[0]["answer"] = ""
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(draft, "questions")
        await session.commit()

    with pytest.raises(BadRequestError, match="答案"):
        await smart_doc_confirm(_confirm_body("missing-answer"), _owner())

    backup_module.backup_service.create.assert_not_awaited()
    async with maker() as session:
        draft = await session.get(SmartDocSession, "missing-answer")
        assert draft.status == "ready"
        assert (await session.execute(select(Question))).scalars().all() == []


@pytest.mark.asyncio
async def test_smart_doc_rejects_ai_uncertain_guess_before_claim(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("uncertain-guess", with_image=False)
    async with maker() as session:
        draft = await session.get(SmartDocSession, "uncertain-guess")
        draft.questions = [{**draft.questions[0], "uncertain": True}]
        await session.commit()

    with pytest.raises(BadRequestError, match="人工核验"):
        await smart_doc_confirm(_confirm_body("uncertain-guess"), _owner())

    backup_module.backup_service.create.assert_not_awaited()
    async with maker() as session:
        draft = await session.get(SmartDocSession, "uncertain-guess")
        assert draft.status == "ready"


@pytest.mark.asyncio
async def test_smart_doc_invalid_tag_does_not_claim_or_import(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("invalid-tag", with_image=False)
    with pytest.raises(BadRequestError, match="标签不存在"):
        await smart_doc_confirm(SmartDocConfirmRequest(
            session_id="invalid-tag", selected_indices=[1], subject_id=1, tag_ids=[99],
        ), _owner())
    async with maker() as session:
        draft = await session.get(SmartDocSession, "invalid-tag")
        assert draft.status == "ready"
        assert (await session.execute(select(Question))).scalars().all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "upload_name,expected_name,expected_format",
    [
        ("folder\\原卷.pdf", "原卷.pdf", "pdf"),
        ("原卷.docx", "原卷.docx", "docx"),
    ],
)
async def test_smart_doc_history_keeps_real_source_name_and_format(
    smart_doc_env, monkeypatch, upload_name, expected_name, expected_format,
):
    maker, _upload_root, _prepare_session = smart_doc_env
    session_id = f"source-{expected_format}"
    monkeypatch.setattr(parser_module.smart_doc_parser, "parse", lambda *_: {
        "session_id": session_id, "text": "一段足够长的题目文字和答案",
        "image_urls": [], "image_count": 0, "filename": upload_name,
    })
    if expected_format == 'pdf':
        # PDF now crosses an asynchronous process boundary; retain the same
        # provenance fixture and assertions at that extraction seam.
        monkeypatch.setattr(imports_api, 'parse_pdf_document', AsyncMock(return_value={
            'session_id': session_id, 'text': '一段足够长的题目文字和答案',
            'image_urls': [], 'image_count': 0, 'filename': upload_name,
        }))
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", AsyncMock(return_value={
        "total_count": 1,
        "questions": [{
            "type": 5, "difficulty": 3, "content_full": "无图题",
            "options": None, "answer": "A", "explanation": None,
        }],
    }))
    preview = await smart_doc_import(
        UploadFile(file=io.BytesIO(_valid_upload_bytes(expected_format)), filename=upload_name), _owner(),
    )
    from tests.document_review_fixtures import reviewed_doc_body
    await smart_doc_confirm(await reviewed_doc_body(preview.data["session_id"]), _owner())

    async with maker() as session:
        record = (await session.execute(select(ImportRecord))).scalar_one()
        draft = await session.get(SmartDocSession, session_id)
    assert record.filename == expected_name
    assert record.format == expected_format
    assert draft.source_filename == expected_name
    assert draft.source_format == expected_format


@pytest.mark.asyncio
async def test_preview_survives_process_memory_reset(smart_doc_env, monkeypatch):
    """IMP-04: 预览建立后换 worker/重启，仍能按原 session_id 确认。"""
    maker, _upload_root, _prepare_session = smart_doc_env
    monkeypatch.setattr(parser_module.smart_doc_parser, "parse", lambda *_: {
        "session_id": "restart-preview", "text": "测试题干和答案", "image_urls": [],
        "image_count": 0,
    })
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", AsyncMock(return_value={
        "total_count": 1,
        "questions": [{
            "type": 5, "difficulty": 3, "content_full": "无图题", "options": None,
            "answer": "A", "explanation": None,
        }],
    }))
    upload = UploadFile(file=io.BytesIO(_valid_upload_bytes()), filename="questions.docx")
    preview = await smart_doc_import(upload, _owner())
    assert preview.data["session_id"] == "restart-preview"
    imports_api._smart_doc_sessions.clear()

    from tests.document_review_fixtures import reviewed_doc_body
    response = await smart_doc_confirm(await reviewed_doc_body("restart-preview"), _owner())

    async with maker() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 1
    assert response.data.success == 1


@pytest.mark.asyncio
async def test_concurrent_confirm_writes_one_batch(smart_doc_env, monkeypatch):
    """IMP-02: 同一会话并发确认，数据库最终只能有一批题。"""
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("concurrent-confirm", with_image=False)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def held_backup(*args, **kwargs):
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=5)
        return None

    monkeypatch.setattr(backup_module.backup_service, "create", held_backup)
    first = asyncio.create_task(smart_doc_confirm(_confirm_body("concurrent-confirm"), _owner()))
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = await asyncio.gather(
        *(smart_doc_confirm(_confirm_body("concurrent-confirm"), _owner())
          for _ in range(19)),
        return_exceptions=True,
    )
    release.set()
    results = [await first, *second]

    async with maker() as session:
        questions = (await session.execute(select(Question))).scalars().all()
        records = (await session.execute(select(ImportRecord))).scalars().all()
    assert len(questions) == len(records) == 1, results


@pytest.mark.asyncio
async def test_confirm_retry_returns_original_result(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("retry-result", with_image=False)

    first = await smart_doc_confirm(_confirm_body("retry-result"), _owner())
    second = await smart_doc_confirm(_confirm_body("retry-result"), _owner())
    status = await get_smart_doc_status("retry-result", _owner())

    assert second.data.import_id == first.data.import_id
    assert status.data["status"] == "completed"
    assert status.data["result"]["import_id"] == first.data.import_id
    async with maker() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_cancel_claimed_session_cannot_delete_temporary_images(smart_doc_env):
    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("claimed-cancel")
    async with maker() as session:
        row = await session.get(SmartDocSession, "claimed-cancel")
        row.status = "confirming"
        row.claim_id = "other-worker"
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=5)
        await session.commit()

    with pytest.raises(Exception):
        await cancel_smart_doc_import("claimed-cancel", _owner())
    assert (upload_root / "smart_doc" / "claimed-cancel" / "img_0.png").exists()


@pytest.mark.asyncio
async def test_ready_session_cancel_removes_only_its_temp_images(smart_doc_env):
    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("ready-cancel")
    await prepare_session("other-ready")

    await cancel_smart_doc_import("ready-cancel", _owner())

    assert not (upload_root / "smart_doc" / "ready-cancel").exists()
    assert (upload_root / "smart_doc" / "other-ready" / "img_0.png").exists()
    async with maker() as session:
        assert (await session.get(SmartDocSession, "ready-cancel")).status == "cancelled"


@pytest.mark.asyncio
async def test_status_is_owner_only(smart_doc_env):
    _maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("private-preview", with_image=False)
    stranger = User(id=10, username="stranger", password_hash="x", role="user")

    with pytest.raises(Exception, match="文档导入会话不存在"):
        await get_smart_doc_status("private-preview", stranger)
    with pytest.raises(Exception, match="文档导入会话不存在"):
        await cancel_smart_doc_import("private-preview", stranger)


@pytest.mark.asyncio
async def test_expiry_sweep_preserves_claim_and_recent_orphan(smart_doc_env):
    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("expired-ready")
    await prepare_session("active-claim")
    orphan_old = upload_root / "smart_doc" / "abcdef123456"
    orphan_new = upload_root / "smart_doc" / "fedcba654321"
    orphan_old.mkdir(parents=True)
    orphan_new.mkdir(parents=True)
    old = time.time() - imports_api._SMART_DOC_SESSION_TTL * 3
    os.utime(orphan_old, (old, old))

    async with maker() as session:
        expired = await session.get(SmartDocSession, "expired-ready")
        expired.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
        claimed = await session.get(SmartDocSession, "active-claim")
        claimed.status = "confirming"
        claimed.claim_id = "worker"
        claimed.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=5)
        await session.commit()

    await imports_api._evict_durable_doc_sessions()

    async with maker() as session:
        assert (await session.get(SmartDocSession, "expired-ready")).status == "expired"
    assert not (upload_root / "smart_doc" / "expired-ready").exists()
    assert (upload_root / "smart_doc" / "active-claim" / "img_0.png").exists()
    assert not orphan_old.exists()
    assert orphan_new.exists()


@pytest.mark.asyncio
async def test_expired_claim_retries_same_selection_once(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("expired-claim", with_image=False)
    async with maker() as session:
        row = await session.get(SmartDocSession, "expired-claim")
        row.status = "confirming"
        row.claim_id = "dead-worker"
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        row.selected_indices = [1]
        row.subject_id = 1
        row.tag_ids = []
        await session.commit()

    result = await smart_doc_confirm(_confirm_body("expired-claim"), _owner())

    assert result.data.success == 1
    async with maker() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 1
        assert len((await session.execute(select(ImportRecord))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_dead_claim_after_preview_expiry_reclaims_temp_directory(smart_doc_env):
    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("dead-claim")
    async with maker() as session:
        row = await session.get(SmartDocSession, "dead-claim")
        row.status = "confirming"
        row.claim_id = "dead-worker"
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
        row.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        await session.commit()

    await imports_api._evict_durable_doc_sessions()

    async with maker() as session:
        assert (await session.get(SmartDocSession, "dead-claim")).status == "expired"
    assert not (upload_root / "smart_doc" / "dead-claim").exists()


@pytest.mark.asyncio
async def test_preview_commit_response_loss_preserves_persisted_temp_images(
    smart_doc_env, monkeypatch,
):
    import app.database as database_module

    maker, upload_root, _prepare_session = smart_doc_env
    temp_dir = upload_root / "smart_doc" / "preview-response-loss"
    temp_dir.mkdir(parents=True)
    (temp_dir / "img_0.png").write_bytes(PNG)
    monkeypatch.setattr(parser_module.smart_doc_parser, "parse", lambda *_: {
        "session_id": "preview-response-loss", "text": "测试题干和答案", "image_urls": [],
        "image_count": 1,
    })
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", AsyncMock(return_value={
        "total_count": 1,
        "questions": [{
            "type": 5, "difficulty": 3, "content_full": "有图题 {{img:0}}",
            "options": None, "answer": "A", "explanation": None,
        }],
    }))

    class PreviewResponseFailureSession(AsyncSession):
        async def commit(self):
            had_preview = any(isinstance(obj, SmartDocSession) for obj in self.new)
            await super().commit()
            if had_preview:
                raise RuntimeError("preview response lost")

    monkeypatch.setattr(database_module, "async_session_factory", async_sessionmaker(
        maker.kw["bind"], class_=PreviewResponseFailureSession, expire_on_commit=False,
    ))
    upload = UploadFile(file=io.BytesIO(_valid_upload_bytes()), filename="questions.docx")
    with pytest.raises(RuntimeError, match="preview response lost"):
        await smart_doc_import(upload, _owner())

    async with maker() as session:
        assert (await session.get(SmartDocSession, "preview-response-loss")) is not None
    assert (temp_dir / "img_0.png").read_bytes() == PNG


@pytest.mark.asyncio
async def test_refresh_failure_after_commit_does_not_delete_committed_images(
    smart_doc_env, monkeypatch
):
    """主键在 flush 后已有；refresh 故障不能触发已提交图片补偿。"""
    import app.database as database_module

    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("refresh-failure")

    class RefreshFailureSession(AsyncSession):
        async def refresh(self, instance, *args, **kwargs):
            if isinstance(instance, ImportRecord):
                raise RuntimeError("refresh unavailable")
            return await super().refresh(instance, *args, **kwargs)

    monkeypatch.setattr(
        database_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=RefreshFailureSession, expire_on_commit=False),
    )

    response = await smart_doc_confirm(_confirm_body("refresh-failure"), _owner())

    async with maker() as session:
        question = (await session.execute(select(Question))).scalars().one()
        record = (await session.execute(select(ImportRecord))).scalars().one()
    assert response.data.import_id == record.id
    assert len(question.images) == 1
    assert (upload_root / question.images[0]).read_bytes() == PNG


@pytest.mark.asyncio
async def test_commit_response_failure_can_recover_persisted_import_result(
    smart_doc_env, monkeypatch
):
    """实际 commit 成功但响应失败时，查回导入记录并保留已引用图片。"""
    import app.database as database_module

    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("commit-response-failure")

    class CommitResponseFailureSession(AsyncSession):
        async def commit(self):
            await super().commit()
            if any(isinstance(obj, ImportRecord) for obj in self.identity_map.values()):
                raise RuntimeError("commit response lost")

    monkeypatch.setattr(
        database_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=CommitResponseFailureSession, expire_on_commit=False),
    )

    response = await smart_doc_confirm(_confirm_body("commit-response-failure"), _owner())

    async with maker() as session:
        question = (await session.execute(select(Question))).scalars().one()
        record = (await session.execute(select(ImportRecord))).scalars().one()
    assert response.data.import_id == record.id
    assert record.success_count == 1
    assert (upload_root / question.images[0]).read_bytes() == PNG


@pytest.mark.asyncio
async def test_commit_failure_before_commit_removes_unreferenced_images(
    smart_doc_env, monkeypatch
):
    """提交前失败不能留下题目、导入记录或图片。"""
    import app.database as database_module

    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("before-commit-failure")

    class FailedCommitSession(AsyncSession):
        async def commit(self):
            if any(isinstance(obj, ImportRecord) for obj in self.identity_map.values()):
                raise RuntimeError("commit rejected")
            await super().commit()

    monkeypatch.setattr(
        database_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=FailedCommitSession, expire_on_commit=False),
    )

    with pytest.raises(RuntimeError, match="commit rejected"):
        await smart_doc_confirm(_confirm_body("before-commit-failure"), _owner())

    async with maker() as session:
        assert (await session.execute(select(Question))).scalars().all() == []
        assert (await session.execute(select(ImportRecord))).scalars().all() == []
    assert list((upload_root / "q").rglob("*.png")) == []


@pytest.mark.asyncio
async def test_reused_import_record_id_is_not_mistaken_for_this_commit(
    smart_doc_env, monkeypatch
):
    """同名记录和题目 ID 被复用时，必须用唯一会话 ID 判定本次提交。"""
    import app.database as database_module

    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("record-id-reused", with_image=False)

    class ReusedRecordSession(AsyncSession):
        async def commit(self):
            records = [obj for obj in self.identity_map.values() if isinstance(obj, ImportRecord)]
            if not records:
                return await super().commit()
            same_filename = records[0].filename
            await super().rollback()
            async with maker() as other:
                other.add(Question(
                    id=1, type=5, subject_id=1, difficulty=3,
                    content="other-import", answer="B", images=[],
                ))
                other.add(ImportRecord(
                    id=1, filename=same_filename, format="csv",
                    total_count=0, success_count=0, fail_count=0,
                ))
                await other.commit()
            raise RuntimeError("commit rejected")

    monkeypatch.setattr(
        database_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=ReusedRecordSession, expire_on_commit=False),
    )

    with pytest.raises(RuntimeError, match="commit rejected"):
        await smart_doc_confirm(_confirm_body("record-id-reused"), _owner())

    async with maker() as session:
        questions = (await session.execute(select(Question))).scalars().all()
        records = (await session.execute(select(ImportRecord))).scalars().all()
    assert len(questions) == 1 and questions[0].content == "other-import"
    assert len(records) == 1 and records[0].smart_doc_session_id is None
    assert list((upload_root / "q").rglob("*.png")) == []


@pytest.mark.asyncio
async def test_imageless_commit_response_failure_recovers_exact_attempt(
    smart_doc_env, monkeypatch
):
    """无图文档也必须凭持久化的本次标识恢复提交结果。"""
    import app.database as database_module

    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("imageless-response-failure", with_image=False)

    class CommitResponseFailureSession(AsyncSession):
        async def commit(self):
            await super().commit()
            if any(isinstance(obj, ImportRecord) for obj in self.identity_map.values()):
                raise RuntimeError("commit response lost")

    monkeypatch.setattr(
        database_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=CommitResponseFailureSession, expire_on_commit=False),
    )

    response = await smart_doc_confirm(_confirm_body("imageless-response-failure"), _owner())

    async with maker() as session:
        question = (await session.execute(select(Question))).scalars().one()
        record = (await session.execute(select(ImportRecord))).scalars().one()
    assert question.content == "无图题"
    assert question.images == []
    assert response.data.import_id == record.id
    assert response.data.filename == record.filename
    assert record.filename.startswith("doc-import:imageless-response-failure:")


@pytest.mark.asyncio
async def test_preview_lists_blocked_rows_and_per_row_defects(smart_doc_env, monkeypatch):
    _maker, _upload_root, _prepare = smart_doc_env
    monkeypatch.setattr(parser_module.smart_doc_parser, "parse", lambda *_: {
        "session_id": "defect-preview", "text": "一段足够长的题目文字和答案",
        "image_urls": [], "image_count": 0, "filename": "defect.docx",
    })
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", AsyncMock(return_value={
        "total_count": 2,
        "questions": [
            {"type": 1, "difficulty": 3, "content_full": "选项齐全",
             "options": ["A. 1", "B. 2"], "answer": "A", "explanation": None},
            {"type": 1, "difficulty": 3, "content_full": "选项是图片",
             "options": None, "answer": "A", "explanation": None},
        ],
    }))

    preview = await smart_doc_import(
        UploadFile(file=io.BytesIO(_valid_upload_bytes("docx")), filename="defect.docx"),
        _owner())

    assert preview.data["blocked_indices"] == [2]
    assert preview.data["questions"][1]["defects"] == ["choice_options_missing"]
    assert preview.data["questions"][0]["defects"] == []


@pytest.mark.asyncio
async def test_confirm_names_the_blocked_index_instead_of_failing_blindly(smart_doc_env):
    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("blocked-row", with_image=False)
    async with maker() as session:
        draft = await session.get(SmartDocSession, "blocked-row")
        draft.questions = [
            {"type": 1, "difficulty": 3, "content_full": "选项齐全",
             "options": ["A. 1", "B. 2"], "answer": "A", "explanation": None},
            {"type": 1, "difficulty": 3, "content_full": "选项是图片",
             "options": None, "answer": "A", "explanation": None},
        ]
        await session.commit()

    with pytest.raises(BadRequestError, match=r"第2题.*选项"):
        await smart_doc_confirm(SmartDocConfirmRequest(
            session_id="blocked-row", selected_indices=[1, 2], subject_id=1), _owner())

    backup_module.backup_service.create.assert_not_awaited()
    async with maker() as session:
        draft = await session.get(SmartDocSession, "blocked-row")
        assert draft.status == "ready"
        assert (await session.execute(select(Question))).scalars().all() == []

    result = await smart_doc_confirm(SmartDocConfirmRequest(
        session_id="blocked-row", selected_indices=[1], subject_id=1), _owner())
    assert result.data.success == 1


@pytest.mark.asyncio
async def test_draft_snapshot_exposes_defects_and_blocked_indices(smart_doc_env):
    from app.services import document_review

    maker, _upload_root, prepare_session = smart_doc_env
    await prepare_session("snapshot-defects", with_image=False)
    async with maker() as session:
        draft = await session.get(SmartDocSession, "snapshot-defects")
        draft.questions = [{"type": 1, "difficulty": 3, "content_full": "选项是图片",
                            "options": None, "answer": "A", "explanation": None}]
        await session.commit()
        snapshot = document_review.snapshot(draft)

    assert snapshot["blocked_indices"] == [1]
    assert snapshot["questions"][0]["defects"] == ["choice_options_missing"]
    assert snapshot["questions"][0]["import_blocked"] is True
