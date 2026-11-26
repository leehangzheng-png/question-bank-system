"""批次执行器：串行、跳过并记台账、幂等创建、租约保护（P3 Task 3）。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.exceptions import BadRequestError
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.question import Question
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

ANALYSIS = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
PAPER = '培优专题/专题1.4 有理数的乘除（人教版）（原卷版）.docx'
OTHER = '培优专题/专题1.5 有理数的乘方（人教版）（解析版）.docx'

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def env_batch(batch_env):
    maker, corpus, monkeypatch = batch_env
    spec = {name: docx_bytes(name) for name in (ANALYSIS, PAPER)}
    write_corpus(corpus, spec)
    calls = stub_extraction(monkeypatch, {name: two_choice_questions() for name in (ANALYSIS, PAPER)})
    return maker, corpus, calls


async def _setup(env, names=(ANALYSIS, PAPER), *, by_name=None):
    maker, corpus, monkeypatch = env
    spec = {name: docx_bytes(name) for name in names}
    write_corpus(corpus, spec)
    by_name = by_name or {name: two_choice_questions() for name in names}
    calls = stub_extraction(monkeypatch, by_name)
    return maker, corpus, calls


async def _create(maker, corpus, *, request_id='r' * 32, policy='analysis_only'):
    async with maker() as db:
        return await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy=policy, dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id=request_id)


async def _rows(maker, batch_id):
    async with maker() as db:
        rows = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch_id).order_by(ImportBatchItem.ordinal))).scalars().all()
        batch = await db.get(ImportBatch, batch_id)
    return rows, batch


async def test_batch_runs_files_serially_and_records_each_item(env_batch):
    maker, corpus, calls = env_batch
    batch = await _create(maker, corpus)
    summary = await worker.run_batch(batch.id, generation='g' * 32)

    rows, final = await _rows(maker, batch.id)
    by_rel = {row.rel_path: row for row in rows}
    assert by_rel[ANALYSIS].error_message is None, by_rel[ANALYSIS].error_message
    assert by_rel[ANALYSIS].status == 'imported'
    assert by_rel[PAPER].status == 'skipped' and by_rel[PAPER].skip_code == 'version_policy'
    assert calls['calls'] == [Path(ANALYSIS).name], '原卷版被策略跳过，不得真去解析'
    assert final.status == 'completed'
    assert summary.succeeded == 1 and summary.skipped == 1 and summary.failed == 0
    assert summary.questions_imported == 2
    async with maker() as db:
        assert (await db.execute(sa.select(sa.func.count()).select_from(Question))).scalar() == 2


async def test_rejected_file_is_skipped_and_batch_continues(env_batch):
    maker, corpus, _calls = env_batch
    import app.services.smart_doc_parser as parser_module
    from tests.import_batch_support import canned_preview
    original = parser_module.smart_doc_parser.parse

    def flaky(path, filename=''):
        if Path(ANALYSIS).name in filename:
            raise BadRequestError('带圈编号存在题目/子项歧义；请改用普通题号或显式【题目N】标记后导入')
        return original(path, filename)

    parser_module.smart_doc_parser.parse = flaky
    try:
        batch = await _create(maker, corpus, request_id='u' * 32)
        summary = await worker.run_batch(batch.id, generation='g' * 32)
    finally:
        parser_module.smart_doc_parser.parse = original

    rows, final = await _rows(maker, batch.id)
    by_rel = {row.rel_path: row for row in rows}
    assert final.status == 'completed', (final.status, by_rel[ANALYSIS].skip_reason)
    assert by_rel[ANALYSIS].status == 'skipped'
    assert by_rel[ANALYSIS].skip_code == 'structure'
    assert '带圈编号' in by_rel[ANALYSIS].skip_reason
    assert by_rel[PAPER].skip_code == 'version_policy'
    assert summary.failed == 0 and summary.skipped == 2
    assert summary.by_skip_code == {'structure': 1, 'version_policy': 1}


async def test_rerun_same_request_id_returns_existing_batch(env_batch):
    maker, corpus, _calls = env_batch
    first = await _create(maker, corpus)
    second = await _create(maker, corpus)
    assert second.id == first.id
    async with maker() as db:
        assert (await db.execute(sa.select(sa.func.count()).select_from(ImportBatch))).scalar() == 1


async def test_duplicate_sha256_across_batches_reuses_the_import_record(env_batch):
    maker, corpus, calls = env_batch
    batch = await _create(maker, corpus)
    await worker.run_batch(batch.id, generation='g' * 32)
    calls['calls'].clear()

    again = await _create(maker, corpus, request_id='s' * 32)
    summary = await worker.run_batch(again.id, generation='h' * 32)
    rows, _final = await _rows(maker, again.id)
    by_rel = {row.rel_path: row for row in rows}
    # 判据是产品侧事实（ImportRecord.source_digest）：库里确实有这些题，
    # 所以这一行记 imported 并复用旧记录，而不是假装"跳过"（复审 C-1）。
    assert {row.status for row in rows} == {'imported', 'skipped'}
    assert by_rel[ANALYSIS].status == 'imported'
    assert by_rel[ANALYSIS].skip_code == 'dedup_unchanged'
    assert by_rel[ANALYSIS].import_record_id is not None
    assert by_rel[PAPER].skip_code == 'version_policy'
    assert calls['calls'] == [], '未变原件不得重复解析'
    # 三栏是"累计事实"：本次运行没有新增题，但台账合计仍是上一批的 2 题
    assert summary.questions_imported == 2


async def test_resume_after_crash_does_not_reimport_unchanged_file(env_batch):
    maker, corpus, calls = env_batch
    batch = await _create(maker, corpus)
    await worker.run_batch(batch.id, generation='g' * 32)
    calls['calls'].clear()

    # 模拟进程被杀：批次停在 running、租约过期、首项停在 running
    async with maker() as db:
        row = await db.get(ImportBatch, batch.id)
        row.status = 'running'
        row.claim_token = None
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)
        analysis = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.rel_path == ANALYSIS))).scalar_one()
        # 模拟：导入记录已写、台账行还没落定就被杀
        analysis.status = 'running'
        await db.commit()

    summary = await worker.run_batch(batch.id, generation='g' * 32)
    rows, final = await _rows(maker, batch.id)
    by_rel = {row.rel_path: row for row in rows}
    assert final.status == 'completed'
    # 崩溃时台账行停在 running、import_record_id 还没写：接管必须按 ImportRecord
    # 反查，把这一行认回 imported，而不是再确认一次（复审 C-1）。
    assert by_rel[ANALYSIS].status == 'imported'
    assert by_rel[ANALYSIS].skip_code == 'dedup_unchanged'
    assert by_rel[ANALYSIS].import_record_id is not None
    assert calls['calls'] == []
    async with maker() as db:
        assert (await db.execute(sa.select(sa.func.count()).select_from(Question))).scalar() == 2


async def test_cancel_stops_at_item_boundary_and_keeps_ledger(env_batch):
    maker, corpus, _calls = env_batch
    batch = await _create(maker, corpus, request_id='t' * 32)
    async with maker() as db:
        db.add(ImportBatchItem(batch_id=batch.id, ordinal=3, rel_path='x.docx',
                               abs_path=str(corpus / 'x.docx'), sha256='e' * 64, size_bytes=10,
                               container='docx', status='pending', policy_decision='include'))
        row = await db.get(ImportBatch, batch.id)
        row.total_items = 3
        await db.commit()

    heartbeats = {'n': 0}

    async def heartbeat():
        # 心跳里模拟用户点取消：当前这一份跑完才停，剩余项保持 pending。
        heartbeats['n'] += 1
        if heartbeats['n'] == 1:
            async with maker() as db:
                row = await db.get(ImportBatch, batch.id)
                row.status = 'cancelling'
                await db.commit()

    summary = await worker.run_batch(batch.id, generation='g' * 32, heartbeat=heartbeat)
    rows, final = await _rows(maker, batch.id)
    by_rel = {row.rel_path: row for row in rows}
    assert final.status == 'cancelled', [(r.ordinal, r.status, r.error_message) for r in rows]
    assert by_rel[ANALYSIS].status == 'imported'
    assert by_rel['x.docx'].status == 'pending', '边界处停止，剩余项保持 pending'
    assert summary.succeeded == 1
    assert heartbeats['n'] == 1


async def test_stale_claim_cannot_be_stolen_by_second_worker(env_batch):
    maker, corpus, _calls = env_batch
    batch = await _create(maker, corpus)
    await worker.run_batch(batch.id, generation='g' * 32)
    async with maker() as db:
        row = await db.get(ImportBatch, batch.id)
        row.status = 'running'
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=10)
        row.claim_token = 'live' * 16
        await db.commit()

    with pytest.raises(BadRequestError, match='正在'):
        await worker.run_batch(batch.id, generation='k' * 32)


async def test_summary_counts_equal_ledger_rows(env_batch):
    maker, corpus, _calls = env_batch
    batch = await _create(maker, corpus)
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    rows, _final = await _rows(maker, batch.id)
    assert summary.succeeded == sum(1 for row in rows if row.status == 'imported')
    assert summary.skipped == sum(1 for row in rows if row.status == 'skipped')
    assert summary.failed == sum(1 for row in rows if row.status == 'failed')
    assert summary.succeeded + summary.skipped + summary.failed == len(rows)
    assert summary.by_skip_code.get('version_policy') == 1
