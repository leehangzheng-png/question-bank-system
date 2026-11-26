"""IMP-07: image-aware file import duplicate detection."""

from __future__ import annotations

import hashlib
from unittest.mock import AsyncMock

from tests.image_fixtures import make_image

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, install_sqlite_foreign_keys
from app.models.question import Question
from app.models.subject import Subject
from app.services.import_dedup import fingerprint_question, persisted_image_digests
from app.services.image_service import ImageService
from app.services.import_service import ImportService
from app.services.parsers.base_parser import ParsedQuestion


PNG_A = make_image(color="red")
PNG_B = make_image(color="blue")


def _question(images: list[bytes]) -> ParsedQuestion:
    return ParsedQuestion(
        type=5, subject_id=1, row_index=1,
        content="观察 {{img:0}}", answer="结果", images=images,
    )


def test_image_fingerprint_uses_bytes_and_storage_order():
    assert fingerprint_question(_question([PNG_A])) != fingerprint_question(_question([PNG_B]))
    assert fingerprint_question(_question([PNG_A])) == fingerprint_question(_question([bytes(PNG_A)]))
    assert fingerprint_question(_question([PNG_A, PNG_B])) != fingerprint_question(_question([PNG_B, PNG_A]))
    assert fingerprint_question(_question([PNG_A])) != fingerprint_question(_question([PNG_A, PNG_B]))


def test_no_image_fingerprint_keeps_legacy_hash():
    question = _question([])
    assert fingerprint_question(question) == Question.compute_hash(
        question.content, question.type, question.options, question.answer,
    )


def test_persisted_digest_requires_safe_complete_files(tmp_path):
    path = tmp_path / "q" / "1" / "1_0.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(PNG_A)
    expected = (hashlib.sha256(PNG_A).hexdigest(),)
    assert persisted_image_digests(["q/1/1_0.png"], tmp_path) == expected
    assert persisted_image_digests(["q/1/missing.png"], tmp_path) is None
    assert persisted_image_digests(["../outside.png"], tmp_path) is None


def test_persisted_digest_accepts_large_image_already_saved(tmp_path):
    path = tmp_path / "q" / "1" / "large.png"
    path.parent.mkdir(parents=True)
    data = PNG_A + b"x" * (30 * 1024 * 1024)
    path.write_bytes(data)
    assert persisted_image_digests(["q/1/large.png"], tmp_path) == (
        hashlib.sha256(data).hexdigest(),
    )


@pytest.fixture
async def import_env(tmp_path, monkeypatch):
    import app.services.import_service as import_module

    # 解析器在此夹具中被模拟；确认服务仍需要真实路径以检查文件预算。
    for name in (
        "source.docx", "same-batch.docx", "first.docx", "second.docx",
        "legacy.docx", "unsafe.docx", "plain.docx", "bad.docx",
        "missing.docx", "many.docx", "stale.docx",
    ):
        (tmp_path / name).write_bytes(b"fixture")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dedup.db'}")
    install_sqlite_foreign_keys(engine)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add(Subject(id=1, name="查重科目"))
        await session.commit()

    image_store = ImageService()
    image_store._upload_root = tmp_path / "uploads"
    monkeypatch.setattr(import_module, "async_session_factory", maker)
    monkeypatch.setattr(import_module, "image_service", image_store)
    monkeypatch.setattr(import_module.backup_service, "create", AsyncMock(return_value=None))

    questions: list[ParsedQuestion] = []

    class FixtureParser:
        def parse(self, _file_path):
            return questions

    monkeypatch.setitem(import_module._PARSER_MAP, "docx", FixtureParser)

    def set_questions(items: list[ParsedQuestion]) -> None:
        nonlocal questions
        questions = items

    yield ImportService(), maker, image_store._upload_root, set_questions
    await engine.dispose()


def _row(row_index: int, images: list[bytes]) -> ParsedQuestion:
    return ParsedQuestion(
        type=5, subject_id=1, row_index=row_index,
        content="相同题干 {{img:0}}", answer="答案", images=images,
    )


@pytest.mark.asyncio
async def test_different_images_same_text_are_not_skipped(import_env, tmp_path):
    service, maker, _uploads, set_questions = import_env
    set_questions([_row(1, [PNG_A]), _row(2, [PNG_B])])
    source = tmp_path / "source.docx"
    source.write_bytes(b"fixture")

    result = await service.confirm(source, "docx", ["row_1", "row_2"])

    assert (result["success"], result["duplicates_skipped"]) == (2, 0)
    async with maker() as session:
        rows = (await session.execute(select(Question).order_by(Question.id))).scalars().all()
    assert len(rows) == 2
    assert rows[0].content_hash != rows[1].content_hash


@pytest.mark.asyncio
async def test_same_image_in_one_batch_is_skipped_once(import_env, tmp_path):
    service, maker, _uploads, set_questions = import_env
    set_questions([_row(1, [PNG_A]), _row(2, [bytes(PNG_A)])])
    result = await service.confirm(tmp_path / "same-batch.docx", "docx", ["row_1", "row_2"])
    assert (result["success"], result["duplicates_skipped"]) == (1, 1)
    async with maker() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_same_image_from_other_temporary_file_is_duplicate_in_both_paths(import_env, tmp_path):
    service, maker, _uploads, set_questions = import_env
    first = tmp_path / "first.docx"
    second = tmp_path / "second.docx"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    set_questions([_row(1, [PNG_A])])
    assert (await service.confirm(first, "docx", ["row_1"]))["success"] == 1

    preview = await service.preview(second, "docx")
    result = await service.confirm(second, "docx", ["row_1"])

    assert preview["duplicate_count"] == 1
    assert preview["items"][0]["is_duplicate"] is True
    assert (result["success"], result["duplicates_skipped"]) == (0, 1)
    async with maker() as session:
        assert len((await session.execute(select(Question))).scalars().all()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("incoming,duplicate", [(PNG_A, True), (PNG_B, False)])
async def test_legacy_image_hash_checks_actual_bytes(import_env, tmp_path, incoming, duplicate):
    service, maker, uploads, set_questions = import_env
    legacy = _row(1, [PNG_A])
    legacy_hash = Question.compute_hash(legacy.content, legacy.type, legacy.options, legacy.answer)
    image = uploads / "q" / "1" / "legacy.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(PNG_A)
    async with maker() as session:
        session.add(Question(
            type=5, subject_id=1, content=legacy.content, answer=legacy.answer,
            images=["q/1/legacy.png"], content_hash=legacy_hash,
        ))
        await session.commit()
    set_questions([_row(1, [incoming])])
    source = tmp_path / "legacy.docx"
    source.write_bytes(b"fixture")

    preview = await service.preview(source, "docx")
    result = await service.confirm(source, "docx", ["row_1"])

    assert preview["items"][0]["is_duplicate"] is duplicate
    assert (result["success"], result["duplicates_skipped"]) == (
        (0, 1) if duplicate else (1, 0)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("image_path", ["q/1/missing.png", "../outside.png"])
async def test_unreadable_legacy_image_never_proves_duplicate(import_env, tmp_path, image_path):
    service, maker, _uploads, set_questions = import_env
    row = _row(1, [PNG_A])
    legacy_hash = Question.compute_hash(row.content, row.type, row.options, row.answer)
    async with maker() as session:
        session.add(Question(
            type=5, subject_id=1, content=row.content, answer=row.answer,
            images=[image_path], content_hash=legacy_hash,
        ))
        await session.commit()
    set_questions([row])
    source = tmp_path / "unsafe.docx"
    source.write_bytes(b"fixture")

    assert (await service.preview(source, "docx"))["duplicate_count"] == 0
    result = await service.confirm(source, "docx", ["row_1"])
    assert (result["success"], result["duplicates_skipped"]) == (1, 0)


@pytest.mark.asyncio
async def test_no_image_duplicate_hash_remains_compatible(import_env, tmp_path):
    service, _maker, _uploads, set_questions = import_env
    set_questions([ParsedQuestion(type=5, subject_id=1, row_index=1, content="无图", answer="答案")])
    source = tmp_path / "plain.docx"
    source.write_bytes(b"fixture")
    assert (await service.confirm(source, "docx", ["row_1"]))["success"] == 1
    assert (await service.preview(source, "docx"))["duplicate_count"] == 1
    result = await service.confirm(source, "docx", ["row_1"])
    assert (result["success"], result["duplicates_skipped"]) == (0, 1)


@pytest.mark.asyncio
async def test_invalid_image_is_failure_even_with_legacy_text_hash(import_env, tmp_path):
    service, maker, _uploads, set_questions = import_env
    row = _row(1, [b"invalid-image"])
    legacy_hash = Question.compute_hash(row.content, row.type, row.options, row.answer)
    async with maker() as session:
        session.add(Question(
            type=5, subject_id=1, content=row.content, answer=row.answer,
            images=[], content_hash=legacy_hash,
        ))
        await session.commit()
    set_questions([row])
    source = tmp_path / "bad.docx"
    source.write_bytes(b"fixture")
    assert (await service.preview(source, "docx"))["duplicate_count"] == 0
    result = await service.confirm(source, "docx", ["row_1"])
    assert (result["success"], result["fail"], result["duplicates_skipped"]) == (0, 1, 0)


@pytest.mark.asyncio
async def test_missing_placeholder_is_failure_even_with_matching_no_image_hash(import_env, tmp_path):
    service, maker, _uploads, set_questions = import_env
    row = _row(1, [])
    legacy_hash = Question.compute_hash(row.content, row.type, row.options, row.answer)
    async with maker() as session:
        session.add(Question(
            type=5, subject_id=1, content=row.content, answer=row.answer,
            images=[], content_hash=legacy_hash,
        ))
        await session.commit()
    set_questions([row])
    source = tmp_path / "missing.docx"
    source.write_bytes(b"fixture")
    assert (await service.preview(source, "docx"))["duplicate_count"] == 0
    result = await service.confirm(source, "docx", ["row_1"])
    assert (result["success"], result["fail"], result["duplicates_skipped"]) == (0, 1, 0)


@pytest.mark.asyncio
async def test_confirmation_reuses_candidate_query_and_image_digest_per_batch(
    import_env, tmp_path, monkeypatch,
):
    import app.services.import_service as import_module

    service, maker, uploads, set_questions = import_env
    legacy = _row(1, [PNG_A])
    old_hash = Question.compute_hash(legacy.content, legacy.type, legacy.options, legacy.answer)
    path = uploads / "q" / "1" / "legacy.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(PNG_A)
    async with maker() as session:
        session.add(Question(
            type=5, subject_id=1, content=legacy.content, answer=legacy.answer,
            images=["q/1/legacy.png"], content_hash=old_hash,
        ))
        await session.commit()

    digest_reads = 0
    real_digest = import_module.persisted_image_digests

    def count_real_digest(*args):
        nonlocal digest_reads
        digest_reads += 1
        return real_digest(*args)

    monkeypatch.setattr(import_module, "persisted_image_digests", count_real_digest)
    candidate_queries = 0

    def count_queries(_connection, _cursor, statement, _parameters, _context, _executemany):
        nonlocal candidate_queries
        if "FROM questions" in statement and "content_hash" in statement:
            candidate_queries += 1

    event.listen(maker.kw["bind"].sync_engine, "before_cursor_execute", count_queries)
    set_questions([_row(index, [PNG_B + bytes([index])]) for index in range(1, 11)])
    result = await service.confirm(
        tmp_path / "many.docx", "docx", [f"row_{index}" for index in range(1, 11)],
    )
    assert (result["success"], result["duplicates_skipped"]) == (10, 0)
    assert candidate_queries == 1
    assert digest_reads == 1


@pytest.mark.asyncio
async def test_edited_question_with_stale_legacy_hash_does_not_hide_original(import_env, tmp_path):
    service, maker, uploads, set_questions = import_env
    original = _row(1, [PNG_A])
    old_hash = Question.compute_hash(
        original.content, original.type, original.options, original.answer,
    )
    path = uploads / "q" / "1" / "edited.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(PNG_A)
    async with maker() as session:
        session.add(Question(
            type=5, subject_id=1, content="后来编辑的题干 {{img:0}}",
            answer=original.answer, images=["q/1/edited.png"], content_hash=old_hash,
        ))
        await session.commit()
    set_questions([original])
    source = tmp_path / "stale.docx"
    source.write_bytes(b"fixture")

    assert (await service.preview(source, "docx"))["duplicate_count"] == 0
    result = await service.confirm(source, "docx", ["row_1"])
    assert (result["success"], result["duplicates_skipped"]) == (1, 0)
