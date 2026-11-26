"""断点续跑与机器预核验来源标记（P3 Task 3）。"""
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.question import Question
from app.models.smart_doc_session import SmartDocSession
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

ANALYSIS = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
PAPER = '培优专题/专题1.4 有理数的乘除（人教版）（原卷版）.docx'

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def env_batch(batch_env):
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {name: docx_bytes(name) for name in (ANALYSIS, PAPER)})
    calls = stub_extraction(monkeypatch, {name: two_choice_questions() for name in (ANALYSIS, PAPER)})
    return maker, corpus, calls


async def _create(maker, corpus, request_id='r' * 32):
    async with maker() as db:
        return await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id=request_id)


async def test_machine_review_provenance_is_marked_as_batch(env_batch):
    """机器预核验必须与真人核验可区分：草稿里 reviewed_by = batch:<批次id>。"""
    maker, corpus, _calls = env_batch
    batch = await _create(maker, corpus)
    await worker.run_batch(batch.id, generation='g' * 32)

    async with maker() as db:
        item = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.rel_path == ANALYSIS))).scalar_one()
        assert item.session_id
        session = await db.get(SmartDocSession, item.session_id)
    edits = (session.review_state or {}).get('edits', {})
    assert edits, '机器预核验必须留下草稿审核痕迹'
    assert {row['reviewed_by'] for row in edits.values()} == {f'batch:{batch.id}'}


async def test_rerunning_a_finished_batch_changes_nothing(env_batch):
    maker, corpus, calls = env_batch
    batch = await _create(maker, corpus)
    first = await worker.run_batch(batch.id, generation='g' * 32)
    async with maker() as db:
        questions_after_first = (await db.execute(
            sa.select(sa.func.count()).select_from(Question))).scalar()
    calls['calls'].clear()

    second = await worker.run_batch(batch.id, generation='h' * 32)
    async with maker() as db:
        questions_after_second = (await db.execute(
            sa.select(sa.func.count()).select_from(Question))).scalar()
        batch_row = await db.get(ImportBatch, batch.id)

    assert calls['calls'] == []
    assert questions_after_first == questions_after_second == 2
    assert second.questions_imported == first.questions_imported
    assert batch_row.status == 'completed'


async def test_auto_review_off_leaves_rows_for_human_review(env_batch):
    """关掉机器预核验时，批次不得代替人点审核：整件记 review_required。"""
    maker, corpus, calls = env_batch
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id='v' * 32, auto_review=False)
    summary = await worker.run_batch(batch.id, generation='g' * 32)

    async with maker() as db:
        rows = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id))).scalars().all()
        assert (await db.execute(sa.select(sa.func.count()).select_from(Question))).scalar() == 0
    by_rel = {row.rel_path: row for row in rows}
    assert by_rel[ANALYSIS].status == 'skipped'
    assert by_rel[ANALYSIS].skip_code == 'review_required'
    assert summary.questions_imported == 0
    assert calls['calls'] == [Path(ANALYSIS).name], '预览仍要做，否则台账没有题数'
