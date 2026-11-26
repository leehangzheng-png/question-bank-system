"""批次级备份：门禁不削弱、点位数受控、失败即停（P3 Task 6）。"""
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.exceptions import ServiceUnavailableError
from app.models.backup import Backup
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.question import Question
from app.services import backup_service as backup_module
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

A1 = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
A2 = '培优专题/专题1.5 有理数的乘方（人教版）（解析版）.docx'
B1 = '课堂练习/专题2.1 整式（人教版）（解析版）.docx'

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def three_env(batch_env):
    """三个文件、两个顶层目录；备份打桩可计数并可切换失败。"""
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {name: docx_bytes(name) for name in (A1, A2, B1)})
    calls = stub_extraction(monkeypatch, {name: two_choice_questions() for name in (A1, A2, B1)})
    created: list[str] = []

    async def fake_create(note: str = '', **kwargs):
        if fake_create.fail:
            raise ServiceUnavailableError('备份失败（测试注入）')
        created.append(note)
        return None

    fake_create.fail = False
    monkeypatch.setattr(backup_module.backup_service, 'create', fake_create)
    return maker, corpus, calls, created, fake_create


async def _run(maker, corpus, request_id='q' * 32):
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id=request_id)
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    return batch.id, summary


async def _items(maker, batch_id):
    async with maker() as db:
        return (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch_id).order_by(ImportBatchItem.ordinal)
        )).scalars().all()


async def test_checkpoint_fires_per_top_level_directory(three_env):
    maker, corpus, _calls, created, _fake = three_env
    batch_id, summary = await _run(maker, corpus)
    assert summary.succeeded == 3
    # 首个文件前一次 + 进入第二个顶层目录再一次，不是每份一次
    assert len(created) == 2, created
    assert all(note.startswith('批量导入前备份') for note in created)


async def test_manual_confirm_still_backups_by_default(three_env):
    """批次把 backup=False 传进确认，手工单件确认的默认行为必须没变。"""
    import inspect

    from app.api.imports import confirm_document_session, smart_doc_confirm

    # 备份开关只在进程内可见：路由处理函数不得再有 backup 参数，
    # 内部实现的默认值必须是 True（复审 C-3）。
    assert 'backup' not in inspect.signature(smart_doc_confirm).parameters
    assert inspect.signature(confirm_document_session).parameters['backup'].default is True


async def test_backup_failure_stops_batch_and_marks_remaining_failed(three_env):
    maker, corpus, calls, _created, fake_create = three_env
    fake_create.fail = True
    batch_id, summary = await _run(maker, corpus)
    rows = await _items(maker, batch_id)
    assert summary.succeeded == 0
    assert summary.failed == 3
    assert all(row.error_code == 'backup' for row in rows)
    assert calls['calls'] == [], '备份失败后不得再解析任何文件'
    async with maker() as db:
        batch = await db.get(ImportBatch, batch_id)
        assert batch.status == 'failed'
        assert batch.error_code == 'backup'
        assert (await db.execute(sa.select(sa.func.count()).select_from(Question))).scalar() == 0


async def test_backup_count_after_batch_is_bounded(three_env):
    maker, corpus, _calls, created, _fake = three_env
    await _run(maker, corpus)
    assert len(created) < 3, '批次级备份必须少于逐份备份'


async def test_items_record_their_covering_checkpoint(three_env):
    """台账要能回答"这份题在哪个备份点之后"，恢复演练才说得清丢失窗口。

    真实 `backup_service.create` 返回的是自增整数 id 的 Backup 记录，台账列是文本：
    这里刻意用整数 id，钉住"必须显式转成字符串"，否则恢复演练会按类型不匹配算出 0 覆盖。
    """
    maker, corpus, _calls, _created, _fake = three_env
    counter = {'n': 0}

    class Stub:
        def __init__(self, value):
            self.id = value

    async def fake_create(note: str = '', **kwargs):
        counter['n'] += 1
        return Stub(counter['n'])

    backup_module.backup_service.create = fake_create
    batch_id, summary = await _run(maker, corpus, request_id='w' * 32)
    rows = await _items(maker, batch_id)
    assert summary.succeeded == 3
    assert [row.backup_id for row in rows] == ['1', '1', '2']


async def test_flat_corpus_does_not_backup_per_file(batch_env):
    """根目录直属文件归到同一哨兵目录：备份点不得退化回逐份备份（复审 Minor 2）。"""
    maker, corpus, monkeypatch = batch_env
    flat = [f'单独一份{i}（人教版）（解析版）.docx' for i in range(1, 6)]
    write_corpus(corpus, {name: docx_bytes(name) for name in flat})
    stub_extraction(monkeypatch, {name: two_choice_questions() for name in flat})
    created: list[str] = []

    async def fake_create(note: str = '', **kwargs):
        created.append(note)

        class Stub:
            id = 1
        return Stub()

    monkeypatch.setattr(backup_module.backup_service, 'create', fake_create)
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id='f' * 32)
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    assert summary.succeeded == 5
    assert len(created) == 1, f'扁平目录应只打一个备份点，实际 {created}'
