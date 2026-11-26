import asyncio
import hashlib
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.database import Base
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.import_record import ImportRecord
from app.services.image_service import ImageService
from tests.test_exchange_package import sample, archive


@pytest_asyncio.fixture
async def exchange_env(tmp_path, monkeypatch):
    from app.services import exchange_import
    path = tmp_path / 'exchange.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{path.as_posix()}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images = ImageService()
    images._upload_root = tmp_path / 'uploads'
    images._upload_root.mkdir()
    backup = AsyncMock(return_value=SimpleNamespace(id=None, path='isolated-backup'))
    monkeypatch.setattr(exchange_import, 'async_session_factory', factory)
    monkeypatch.setattr(exchange_import, 'image_service', images)
    monkeypatch.setattr(exchange_import.backup_service, 'create', backup)
    async with factory.begin() as db:
        db.add(Subject(id=1, name='已有科目', sort=9))
    manifest, assets = sample()
    payload = archive(manifest, assets)
    try:
        yield SimpleNamespace(service=exchange_import, factory=factory, images=images, path=path,
            backup=backup, payload=payload, digest=hashlib.sha256(payload).hexdigest(), manifest=manifest, assets=assets)
    finally:
        await engine.dispose()


async def counts(env):
    async with env.factory() as db:
        return tuple([await db.scalar(select(func.count()).select_from(model))
            for model in (Question, Subject, Tag, ImportRecord)])


@pytest.mark.asyncio
async def test_package_import_maps_subjects_preserves_images_unknown_and_replays(exchange_env):
    env = exchange_env
    preview = await env.service.preview(env.payload, 'original.qbank')
    assert preview.question_count == 6 and preview.unknown_count == 1
    assert preview.source_fingerprint == env.digest
    first = await env.service.confirm(env.payload, 'original.qbank', env.digest, 17)
    second = await env.service.confirm(env.payload, 'renamed.qbank', env.digest, 17)
    assert first == second
    assert first['success'] == 6 and first['fail'] == 0
    assert await counts(env) == (6, 3, 1, 1)
    async with env.factory() as db:
        questions = list((await db.scalars(select(Question).order_by(Question.id))).all())
        assert all(q.subject_id != 1 for q in questions)
        assert questions[-1].answer_status == 'unknown' and questions[-1].answer is None
        assert questions[-1].answer_review_original == '待核验原值'
        assert questions[2].answer is False
        paths = {p for q in questions for p in q.images}
        assert len(paths) == 1
        assert (env.images._upload_root / next(iter(paths))).read_bytes() == next(iter(env.assets.values()))


@pytest.mark.asyncio
async def test_invalid_package_and_changed_file_do_not_backup_or_write(exchange_env):
    from app.exceptions import BadRequestError
    env = exchange_env
    for data, digest in [(b'not zip', env.digest), (env.payload, '0' * 64)]:
        with pytest.raises(BadRequestError):
            await env.service.confirm(data, 'original.qbank', digest, 17)
    assert await counts(env) == (0, 1, 0, 0)
    env.backup.assert_not_awaited()


@pytest.mark.asyncio
async def test_image_write_failure_rolls_back_metadata_and_reclaims_owned_file(exchange_env, monkeypatch):
    env = exchange_env
    original = env.images.save_bytes

    def failing(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('simulated write failure')

    monkeypatch.setattr(env.images, 'save_bytes', failing)
    with pytest.raises(OSError):
        await env.service.confirm(env.payload, 'original.qbank', env.digest, 17)
    assert await counts(env) == (0, 1, 0, 0)
    assert not [p for p in env.images._upload_root.rglob('*') if p.is_file()]


@pytest.mark.asyncio
async def test_concurrent_replay_imports_only_once(exchange_env):
    env = exchange_env
    first, second = await asyncio.gather(*[env.service.confirm(env.payload, 'original.qbank', env.digest, 17) for _ in range(2)])
    assert first == second
    assert await counts(env) == (6, 3, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('committed', [False, True])
@pytest.mark.parametrize('failure', [OSError, asyncio.CancelledError])
async def test_uncertain_commit_preserves_committed_images_and_cleans_rollback(exchange_env, monkeypatch, committed, failure):
    env = exchange_env
    original = AsyncSession.commit
    injected = False

    async def failing(db):
        nonlocal injected
        if not injected:
            injected = True
            if committed:
                await original(db)
            raise failure('commit acknowledgement lost')
        return await original(db)

    monkeypatch.setattr(AsyncSession, 'commit', failing)
    with pytest.raises(failure):
        await env.service.confirm(env.payload, 'original.qbank', env.digest, 17)
    assert await counts(env) == ((6, 3, 1, 1) if committed else (0, 1, 0, 0))
    files = [p for p in env.images._upload_root.rglob('*') if p.is_file()]
    assert len(files) == (1 if committed else 0)
    retry = await env.service.confirm(env.payload, 'original.qbank', env.digest, 17)
    assert retry['success'] == 6
    assert await counts(env) == (6, 3, 1, 1)


@pytest.mark.asyncio
async def test_cancel_during_image_write_waits_for_thread_before_reclaim(exchange_env, monkeypatch):
    env = exchange_env
    original = env.images.save_bytes
    started, finish = threading.Event(), threading.Event()
    def delayed(*args, **kwargs):
        started.set()
        assert finish.wait(10)
        return original(*args, **kwargs)
    monkeypatch.setattr(env.images, 'save_bytes', delayed)
    task = asyncio.create_task(env.service.confirm(env.payload, 'original.qbank', env.digest, 17))
    try:
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await counts(env) == (0, 1, 0, 0)
    assert not [p for p in env.images._upload_root.rglob('*') if p.is_file()]
