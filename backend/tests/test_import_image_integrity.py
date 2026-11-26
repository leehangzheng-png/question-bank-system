"""普通文件导入中图片与题目事务边界的回归测试。"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock

from tests.image_fixtures import make_image

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base, install_sqlite_foreign_keys
from app.models.question import Question
from app.models.subject import Subject
from app.services.image_service import ImageService
from app.services.import_service import ImportService
from app.services.parsers.base_parser import ParsedQuestion
from app.exceptions import BadRequestError


PNG = make_image()


@pytest.mark.asyncio
async def test_csv_parse_errors_appear_in_preview_and_confirm_accounting(import_env, tmp_path):
    service, maker, subject_id, _, _ = import_env
    source = tmp_path / "mixed.csv"
    source.write_text(
        "type,content,options,answer\n"
        "1,Good question,A|B,A\n"
        "1,,A|B,B\n",
        encoding="utf-8",
    )

    preview = await service.preview(source, "csv")
    assert preview["total_count"] == 1
    assert preview["items"][0]["token"] == "row_2"
    assert preview["parse_error_count"] == 1
    assert preview["parse_errors"] == [{"row": 3, "reason": "题目内容为空"}]

    result = await service.confirm(source, "csv", ["row_2"], subject_id=subject_id)
    assert (result["total"], result["success"], result["fail"], result["duplicates_skipped"]) == (2, 1, 1, 0)
    assert result["errors"] == [{"row": 3, "reason": "题目内容为空"}]


@pytest.mark.asyncio
async def test_confirm_rejects_tokens_missing_after_reparse(import_env, tmp_path):
    service, _, subject_id, _, _ = import_env
    source = tmp_path / "changed.csv"
    source.write_text("content,answer\nOnly question,A\n", encoding="utf-8")
    with pytest.raises(BadRequestError, match="预览所选题目"):
        await service.confirm(source, "csv", ["row_99"], subject_id=subject_id)


@pytest.mark.asyncio
async def test_confirm_rejects_same_row_token_from_changed_file(import_env, tmp_path):
    service, _, subject_id, _, _ = import_env
    source = tmp_path / "changed.csv"
    source.write_text("content,answer\nPreviewed question,A\n", encoding="utf-8")
    preview = await service.preview(source, "csv")
    source.write_text("content,answer\nDifferent question,B\n", encoding="utf-8")
    with pytest.raises(BadRequestError, match="预览文件"):
        await service.confirm(
            source, "csv", ["row_2"], subject_id=subject_id,
            expected_source_fingerprint=preview["source_fingerprint"],
        )


@pytest.mark.asyncio
async def test_csv_all_invalid_rows_still_return_preview_diagnostics(import_env, tmp_path):
    service, _, _, _, _ = import_env
    source = tmp_path / "invalid.csv"
    source.write_text("content,answer\n,A\n", encoding="utf-8")
    preview = await service.preview(source, "csv")
    assert preview["total_count"] == 0
    assert preview["items"] == []
    assert preview["parse_errors"] == [{"row": 2, "reason": "题目内容为空"}]


@pytest.mark.asyncio
async def test_confirm_rejects_changed_csv_interpretation(import_env, tmp_path):
    service, _, subject_id, _, _ = import_env
    source = tmp_path / "options.csv"
    source.write_text("content;answer\nQuestion;A\n", encoding="utf-8")
    preview = await service.preview(source, "csv", csv_delimiter=";")
    with pytest.raises(BadRequestError, match="预览文件"):
        await service.confirm(
            source, "csv", ["row_2"], subject_id=subject_id,
            csv_delimiter=",", expected_source_fingerprint=preview["source_fingerprint"],
        )


@pytest.fixture
async def import_env(tmp_path, monkeypatch):
    import app.services.import_service as import_module

    # 解析器在此夹具中被模拟；确认服务仍需要真实路径以检查文件预算。
    (tmp_path / "fixture.docx").write_bytes(b"fixture")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'import.db'}")
    install_sqlite_foreign_keys(engine)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        subject = Subject(name="导入测试科目")
        session.add(subject)
        await session.commit()
        subject_id = subject.id

    image_store = ImageService()
    image_store._upload_root = tmp_path / "uploads"
    monkeypatch.setattr(import_module, "async_session_factory", maker)
    monkeypatch.setattr(import_module, "image_service", image_store)
    monkeypatch.setattr(import_module.backup_service, "create", AsyncMock(return_value=None))

    def set_questions(questions: list[ParsedQuestion]) -> None:
        class FixtureParser:
            def parse(self, _file_path):
                return questions

        monkeypatch.setitem(import_module._PARSER_MAP, "docx", FixtureParser)

    yield ImportService(), maker, subject_id, image_store._upload_root, set_questions
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_index", [0, 1, 2])
async def test_bad_image_at_any_slot_fails_only_its_question_without_shifting(
    import_env, tmp_path, bad_index
):
    """坏图不应让该题成功，也不应把后图映射到前一个占位符。"""
    service, maker, subject_id, upload_root, set_questions = import_env
    images = [PNG + bytes([index]) for index in range(3)]
    images[bad_index] = b"not-an-image"
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="坏图题 {{img:0}} {{img:1}} {{img:2}}", answer="A", images=images,
        ),
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=2,
            content="好图题 {{img:0}}", answer="B", images=[PNG + b"good"],
        ),
    ])

    result = await service.confirm(tmp_path / "fixture.docx", "docx", ["row_1", "row_2"])

    assert (result["total"], result["success"], result["fail"], result["duplicates_skipped"]) == (2, 1, 1, 0)
    assert result["errors"][0]["row"] == 1
    async with maker() as session:
        questions = (await session.execute(select(Question))).scalars().all()
    assert len(questions) == 1
    assert questions[0].content == "好图题 {{img:0}}"
    assert len(questions[0].images) == 1
    assert (upload_root / questions[0].images[0]).read_bytes() == PNG + b"good"
    assert len(list(upload_root.rglob("*.png"))) == 1


@pytest.mark.asyncio
async def test_second_batch_database_failure_preserves_prior_image_references(
    import_env, tmp_path
):
    """第 101 题数据库失败不应污染前 100 题，也应准确计入失败。"""
    service, maker, subject_id, upload_root, set_questions = import_env
    questions = [
        ParsedQuestion(
            type=5,
            subject_id=subject_id,
            row_index=index + 1,
            content=f"题目 {index} {{{{img:0}}}}",
            answer="A",
            images=[PNG + bytes([index])],
        )
        for index in range(101)
    ]
    set_questions(questions)
    from sqlalchemy import event
    def fail_last(_mapper, _connection, target):
        if target.content.startswith("题目 100 "):
            raise RuntimeError("injected row database failure")
    event.listen(Question, "before_insert", fail_last)
    # Subject validation now runs before any writes; inject a real write failure
    # to retain coverage of the original row savepoint / asset boundary.

    try:
        result = await service.confirm(
            tmp_path / "fixture.docx", "docx", [f"row_{index + 1}" for index in range(101)]
        )
    finally:
        event.remove(Question, "before_insert", fail_last)

    assert (result["total"], result["success"], result["fail"], result["duplicates_skipped"]) == (101, 100, 1, 0)
    assert result["errors"][0]["row"] == 101
    async with maker() as session:
        saved = (await session.execute(select(Question).order_by(Question.id))).scalars().all()
    assert len(saved) == 100
    for index, question in enumerate(saved):
        assert question.content == f"题目 {index} {{{{img:0}}}}"
        assert len(question.images) == 1
        assert (upload_root / question.images[0]).read_bytes() == PNG + bytes([index])
    assert len(list(upload_root.rglob("*.png"))) == 100


@pytest.mark.asyncio
async def test_commit_completed_but_response_failed_keeps_referenced_images(
    import_env, tmp_path, monkeypatch
):
    """提交已落库后即便返回阶段报错，也不得补偿删除已引用图片。"""
    import app.services.import_service as import_module

    service, maker, subject_id, upload_root, set_questions = import_env
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="已提交图片 {{img:0}}", answer="A", images=[PNG],
        )
    ])

    class ResponseFailureSession(AsyncSession):
        async def commit(self):
            await super().commit()
            raise RuntimeError("commit response lost")

    monkeypatch.setattr(
        import_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=ResponseFailureSession, expire_on_commit=False),
    )

    with pytest.raises(RuntimeError, match="commit response lost"):
        await service.confirm(tmp_path / "fixture.docx", "docx", ["row_1"])

    async with maker() as session:
        saved = (await session.execute(select(Question))).scalars().one()
    assert len(saved.images) == 1
    assert (upload_root / saved.images[0]).read_bytes() == PNG


@pytest.mark.asyncio
async def test_file_write_failure_removes_partial_images_and_reports_row(
    import_env, tmp_path, monkeypatch
):
    """文件系统在第二张图写入后报错时，不留下半套图片或成功题。"""
    import app.services.import_service as import_module

    service, maker, subject_id, upload_root, set_questions = import_env
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="不完整 {{img:0}} {{img:1}}", answer="A", images=[PNG, PNG],
        ),
    ])
    original_save = import_module.image_service.save_bytes

    def write_then_fail(*args, **kwargs):
        path = original_save(*args, **kwargs)
        if kwargs["seq"] == 1:
            raise OSError("simulated disk failure")
        return path

    monkeypatch.setattr(import_module.image_service, "save_bytes", write_then_fail)

    result = await service.confirm(tmp_path / "fixture.docx", "docx", ["row_1"])

    assert (result["success"], result["fail"], result["duplicates_skipped"]) == (0, 1, 0)
    assert result["errors"][0]["row"] == 1
    async with maker() as session:
        assert (await session.execute(select(Question))).scalars().all() == []
    assert list(upload_root.rglob("*.png")) == []


@pytest.mark.asyncio
async def test_commit_failure_before_database_commit_rolls_back_rows_and_images(
    import_env, tmp_path, monkeypatch
):
    """最后提交失败必须同时回滚保存点内题目并补偿图片。"""
    import app.services.import_service as import_module

    service, maker, subject_id, upload_root, set_questions = import_env
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="尚未提交 {{img:0}}", answer="A", images=[PNG],
        )
    ])

    class FailedCommitSession(AsyncSession):
        async def commit(self):
            from app.models.import_record import ImportRecord
            if any(isinstance(value,ImportRecord) for value in self.identity_map.values()):
                raise RuntimeError("database commit rejected")
            await super().commit()

    monkeypatch.setattr(
        import_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=FailedCommitSession, expire_on_commit=False),
    )

    with pytest.raises(RuntimeError, match="database commit rejected"):
        await service.confirm(tmp_path / "fixture.docx", "docx", ["row_1"])

    async with maker() as session:
        assert (await session.execute(select(Question))).scalars().all() == []
    assert list(upload_root.rglob("*.png")) == []


@pytest.mark.asyncio
async def test_commit_failure_cleanup_does_not_delete_other_file_with_reused_question_id(
    import_env, tmp_path, monkeypatch
):
    """按题目 ID 清空目录会误删同 ID 的其他资产；补偿只能删本轮路径。"""
    import app.services.import_service as import_module

    service, maker, subject_id, upload_root, set_questions = import_env
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="失败事务 {{img:0}}", answer="A", images=[PNG],
        )
    ])
    other_asset = upload_root / "q" / "1" / "other-import.png"

    class FailedCommitSession(AsyncSession):
        async def commit(self):
            from app.models.import_record import ImportRecord
            if any(isinstance(value,ImportRecord) for value in self.identity_map.values()):
                other_asset.parent.mkdir(parents=True, exist_ok=True)
                other_asset.write_bytes(PNG + b"other")
                raise RuntimeError("database commit rejected")
            await super().commit()

    monkeypatch.setattr(
        import_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=FailedCommitSession, expire_on_commit=False),
    )

    with pytest.raises(RuntimeError, match="database commit rejected"):
        await service.confirm(tmp_path / "fixture.docx", "docx", ["row_1"])

    assert other_asset.read_bytes() == PNG + b"other"
    assert list(other_asset.parent.glob("*.png")) == [other_asset]


@pytest.mark.asyncio
async def test_cancel_during_threaded_image_write_waits_then_cleans_file(
    import_env, tmp_path, monkeypatch
):
    """取消请求时仍须等文件线程结束，再回滚题目并删除本轮文件。"""
    import app.services.import_service as import_module

    service, maker, subject_id, upload_root, set_questions = import_env
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="被取消 {{img:0}}", answer="A", images=[PNG],
        )
    ])
    wrote = threading.Event()
    release = threading.Event()
    original_save = import_module.image_service.save_bytes

    def slow_save(*args, **kwargs):
        path = original_save(*args, **kwargs)
        wrote.set()
        assert release.wait(timeout=5)
        return path

    monkeypatch.setattr(import_module.image_service, "save_bytes", slow_save)
    import_task = asyncio.create_task(
        service.confirm(tmp_path / "fixture.docx", "docx", ["row_1"])
    )
    assert await asyncio.to_thread(wrote.wait, 5)
    import_task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await import_task

    async with maker() as session:
        assert (await session.execute(select(Question))).scalars().all() == []
    assert list(upload_root.rglob("*.png")) == []


@pytest.mark.asyncio
async def test_rollback_failure_still_compensates_images_and_preserves_commit_error(
    import_env, tmp_path, monkeypatch
):
    """回滚本身报错时仍需核对并清理文件，且不掩盖最初提交错误。"""
    import app.services.import_service as import_module

    service, maker, subject_id, upload_root, set_questions = import_env
    set_questions([
        ParsedQuestion(
            type=5, subject_id=subject_id, row_index=1,
            content="回滚报错 {{img:0}}", answer="A", images=[PNG],
        )
    ])

    class FailedRollbackSession(AsyncSession):
        async def commit(self):
            from app.models.import_record import ImportRecord
            if any(isinstance(value,ImportRecord) for value in self.identity_map.values()):
                raise RuntimeError("database commit rejected")
            await super().commit()

        async def rollback(self):
            await super().rollback()
            raise RuntimeError("rollback response lost")

    monkeypatch.setattr(
        import_module,
        "async_session_factory",
        async_sessionmaker(maker.kw["bind"], class_=FailedRollbackSession, expire_on_commit=False),
    )

    with pytest.raises(RuntimeError, match="database commit rejected"):
        await service.confirm(tmp_path / "fixture.docx", "docx", ["row_1"])

    async with maker() as session:
        assert (await session.execute(select(Question))).scalars().all() == []
    assert list(upload_root.rglob("*.png")) == []
