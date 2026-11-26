"""Metadata counts follow committed writes, including nested import flushes."""
from datetime import datetime

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.api.subjects import get_subject_tree
from app.models.question import Question
from app.models.subject import Subject
from app.repositories.question_repo import QuestionRepo
from app.schemas.subject import SubjectUpdate
from app.services.cache_service import cache, CACHE_SUBJECT_TREE
from app.services.subject_service import subject_service
from app.services.import_commit import build_import_question


@pytest_asyncio.fixture
async def sessions(tmp_path):
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'metadata.db'))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as db:
        db.add_all([Subject(id=1, name='同名'), Subject(id=2, name='同名')])
        db.add(Question(id=1, type=3, subject_id=1, difficulty=3, content='原题', answer=True))
    cache.clear()
    yield factory
    cache.clear()
    await engine.dispose()


async def counts(factory):
    async with factory() as db:
        tree = (await get_subject_tree(db)).data
        return {node.id: node.question_count for node in tree}


@pytest.mark.parametrize('operation,expected', [
    ('create', {1: 2, 2: 0}), ('import', {1: 2, 2: 0}),
    ('move', {1: 0, 2: 1}), ('delete', {1: 0, 2: 0}), ('batch', {1: 0, 2: 0}),
])
async def test_question_writes_evict_refilled_counts_only_after_root_commit(sessions, operation, expected):
    assert await counts(sessions) == {1: 1, 2: 0}
    async with sessions() as db:
        if operation == 'create':
            await QuestionRepo().create(db, type=3, subject_id=1, difficulty=3, content='新增', answer=True)
        elif operation == 'import':
            async with db.begin_nested():
                db.add(build_import_question(question_type=3, subject_id=1, difficulty=3,
                    content='导入', options=None, answer=True, explanation=None, tags=[]))
                await db.flush()
        elif operation == 'batch':
            await QuestionRepo().batch_delete(db, [1])
        else:
            question = await db.get(Question, 1)
            if operation == 'move':
                question.subject_id = 2
            else:
                await db.delete(question)
            await db.flush()
        assert cache.get(CACHE_SUBJECT_TREE) is None
        # Simulate a concurrent reader refilling pre-commit state.
        cache.set(CACHE_SUBJECT_TREE, 'old reader snapshot', ttl_seconds=60)
        await db.commit()
        assert cache.get(CACHE_SUBJECT_TREE) is None
    assert await counts(sessions) == expected


async def test_savepoint_commit_does_not_consume_root_subject_invalidation(sessions):
    async with sessions() as db:
        await subject_service.update(db, 1, SubjectUpdate(name='新名'))
        cache.set(CACHE_SUBJECT_TREE, 'concurrent old tree', ttl_seconds=60)
        async with db.begin_nested():
            pass
        assert cache.get(CACHE_SUBJECT_TREE) == 'concurrent old tree'
        await db.commit()
        assert cache.get(CACHE_SUBJECT_TREE) is None


async def test_rollback_cancels_notification_when_session_is_reused(sessions):
    async with sessions() as db:
        await subject_service.update(db, 1, SubjectUpdate(name='未提交'))
        await db.rollback()
        cache.set(CACHE_SUBJECT_TREE, 'valid committed tree', ttl_seconds=60)
        generation = subject_service.cache_generation
        await db.get(Subject, 1)
        await db.commit()
        assert subject_service.cache_generation == generation
        assert cache.get(CACHE_SUBJECT_TREE) == 'valid committed tree'
    cache.clear()
    assert await counts(sessions) == {1: 1, 2: 0}


async def test_failed_import_savepoint_does_not_publish_partial_counts(sessions):
    async with sessions() as db:
        nested = await db.begin_nested()
        db.add(Question(type=3, subject_id=1, difficulty=3, content='失败导入', answer=True))
        await db.flush()
        await nested.rollback()
        await db.commit()
    assert await counts(sessions) == {1: 1, 2: 0}


async def test_equal_timestamp_question_pages_have_no_duplicates_or_omissions(sessions):
    same_time = datetime(2026, 1, 1)
    async with sessions.begin() as db:
        first = await db.get(Question, 1)
        first.updated_at = same_time
        db.add_all([Question(id=i, type=3, subject_id=1, difficulty=3, content=str(i),
                            answer=True, updated_at=same_time) for i in range(2, 10)])
    async with sessions() as db:
        result = []
        for page in range(1, 4):
            rows, total = await QuestionRepo().search(db, page=page, page_size=3)
            assert total == 9
            result.extend(row.id for row in rows)
    assert result == list(range(9, 0, -1))
