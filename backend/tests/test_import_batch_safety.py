"""P3 复审修复批次：崩溃窗口、pair_merge 诚实性、backup 参数不可伪造、台账可信度。

复审三条 Critical 均已核实为真：
  * 件级 `running` 在生产路径不可达（worker 只给批次置 running），
    所以"题目与 ImportRecord 已提交、台账行未落定"这一真实崩溃窗口会被重新导入；
  * `pair_target` 进了执行队列、`paired_with` 无人消费，`pair_merge` 会双份入库；
  * `backup` 写在路由处理函数签名上，被 FastAPI 暴露成 query 参数，
    `?backup=false` 可绕过"确认前自动备份 / 备份失败即不写入"门禁。
"""
import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.api import imports as api
from app.exceptions import BadRequestError
from app.main import app
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.import_record import ImportRecord
from app.models.question import Question
import app.services.smart_doc_parser as parser_module
from app.services.import_batch import planner, service, worker
from tests.import_batch_support import (
    batch_env, canned_preview, docx_bytes, owner, stub_extraction, two_choice_questions,
    write_corpus,
)
from uuid import uuid4

A1 = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
A2 = '培优专题/专题1.5 有理数的乘方（人教版）（解析版）.docx'
PAPER = '培优专题/专题1.4 有理数的乘除（人教版）（原卷版）.docx'
TWIN = '重复副本/与专题1.4逐字节相同.docx'

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def env_batch(batch_env):
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {name: docx_bytes(name) for name in (A1, A2, PAPER)})
    calls = stub_extraction(monkeypatch,
                            {name: two_choice_questions() for name in (A1, A2, PAPER)})
    return maker, corpus, calls, monkeypatch


async def _create(maker, corpus, request_id='r' * 32, policy='analysis_only', **over):
    values = dict(corpus_root=str(corpus), patterns=('*.docx',),
                  source_version_policy=policy, dedup_scope='global', duplicate_policy='skip',
                  subject_id=1, tag_ids=[], request_id=request_id)
    values.update(over)
    async with maker() as db:
        return await service.create_batch(db, user=owner(), **values)


async def _rows(maker, batch_id):
    async with maker() as db:
        return (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch_id).order_by(ImportBatchItem.ordinal)
        )).scalars().all()


async def _batch(maker, batch_id):
    async with maker() as db:
        return await db.get(ImportBatch, batch_id)


async def _question_count(maker):
    async with maker() as db:
        return (await db.execute(sa.select(sa.func.count()).select_from(Question))).scalar()


# ---------------------------------------------------------------- C-1 崩溃窗口

async def test_item_is_claimed_running_before_confirm(env_batch, monkeypatch):
    """件必须先进入 running，接管与并发判断才有可观测事实。"""
    maker, corpus, _calls, _mp = env_batch
    observed = []
    original_confirm = worker.confirm_document_session

    async def spy_confirm(body, user, **kwargs):
        async with maker() as db:
            rows = (await db.execute(sa.select(ImportBatchItem))).scalars().all()
            observed.append(sorted({row.status for row in rows}))
        return await original_confirm(body, user, **kwargs)

    monkeypatch.setattr(worker, 'confirm_document_session', spy_confirm)
    batch = await _create(maker, corpus, request_id='c1a' + '0' * 29)
    await worker.run_batch(batch.id, generation='g' * 32)

    assert any('running' in statuses for statuses in observed), observed
    rows = await _rows(maker, batch.id)
    assert all(row.status in ('imported', 'skipped', 'failed') for row in rows)


async def test_resume_after_committed_confirm_does_not_duplicate(env_batch, monkeypatch):
    """真实崩溃形状：题目与 ImportRecord 已提交，台账行仍是 pending 且没有 import_record_id。"""
    maker, corpus, calls, _mp = env_batch
    batch = await _create(maker, corpus, request_id='c1b' + '0' * 29)
    await worker.run_batch(batch.id, generation='g' * 32)
    before = await _question_count(maker)
    calls['calls'].clear()

    async with maker() as db:
        done = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.status == 'imported'))).scalars().all()
        assert done, '前置条件：至少一件已成功入库'
        victim = done[0]
        record = (await db.execute(sa.select(ImportRecord).where(
            ImportRecord.id == victim.import_record_id))).scalar_one()
        digest = record.source_digest
        victim.status = 'pending'
        victim.import_record_id = None
        victim.session_id = None
        victim.imported_questions = 0
        row = await db.get(ImportBatch, batch.id)
        row.status = 'running'
        row.claim_token = None
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
        await db.commit()

    summary = await worker.run_batch(batch.id, generation='h' * 32)
    after = await _question_count(maker)
    rows = await _rows(maker, batch.id)
    revived = [row for row in rows if row.sha256 == digest]

    assert calls['calls'] == [], '按 ImportRecord.source_digest 反查命中后不得重新解析'
    assert after == before, '崩溃窗口内已提交的题不得二次入库'
    assert revived[0].status == 'imported'
    assert revived[0].skip_code == 'dedup_unchanged'
    assert revived[0].import_record_id and revived[0].imported_questions == 2
    # 台账计数是"累计事实"，不是"本次新增"；本次新增由 questions_imported 不变体现
    assert summary.questions_imported == 4


async def test_second_executor_cannot_advance_a_leased_batch(env_batch):
    """复审 N-1：互斥全部押在批次租约上，所以"两个执行器同时跑同一批"必须被挡住。

    这里直接并发两个 `run_batch`（模拟 cancel→resume 之后旧执行器还活着的情形）：
    第二个要么抢不到所有权而拒绝，要么旧执行器发现 token 换了就停手；
    两者都不能让同一件被确认两次。
    """
    maker, corpus, calls, _mp = env_batch
    batch = await _create(maker, corpus, request_id='n1a' + '0' * 29)

    first, second = await asyncio.gather(
        worker.run_batch(batch.id, generation='g' * 32),
        worker.run_batch(batch.id, generation='h' * 32),
        return_exceptions=True,
    )
    outcomes = [type(x).__name__ if isinstance(x, Exception) else x.status for x in (first, second)]
    refused = [x for x in (first, second) if isinstance(x, BadRequestError)]
    assert len(refused) == 1, f'必须恰好有一个执行器被拒（所有权只有一个）：{outcomes}'
    assert '正在被其他执行器处理' in str(refused[0]), str(refused[0])

    rows = await _rows(maker, batch.id)
    imported = [row for row in rows if row.status == 'imported']
    digests = [row.sha256 for row in imported]
    assert len(digests) == len(set(digests)), '同一原件不得被两个执行器各入一次'
    # 不检查 content_hash 唯一：夹具里两份不同原件故意带相同题目文本，
    # 真正能证明"没双份"的是台账合计 == 库内题数。
    assert sum(row.imported_questions for row in imported) == await _question_count(maker), \
        '台账合计必须等于库内题数，否则就是有件被跑了两次'


async def test_resume_refuses_batch_with_live_lease(env_batch):
    """resume 不能把仍在被执行的批次再交给第二个执行器。"""
    maker, corpus, _calls, _mp = env_batch
    batch = await _create(maker, corpus, request_id='c1c' + '0' * 29)
    async with maker() as db:
        row = await db.get(ImportBatch, batch.id)
        row.status = 'running'
        row.claim_token = 'live' * 16
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=9)
        await db.commit()

    with pytest.raises(BadRequestError, match='执行器持有'):
        await api.resume_import_batch(batch.id, owner())


async def test_dedup_parameters_are_rejected_until_they_do_something(env_batch):
    """复审 I-2：参数存在但执行时从不传，就是给用户一个假开关。"""
    maker, corpus, _calls, _mp = env_batch
    with pytest.raises(BadRequestError, match='global/skip'):
        await _create(maker, corpus, request_id='i2a' + '0' * 29, dedup_scope='subject')
    with pytest.raises(BadRequestError, match='global/skip'):
        await _create(maker, corpus, request_id='i2b' + '0' * 29, duplicate_policy='keep')


# ---------------------------------------------------------------- N-4 件内失去所有权

async def test_takeover_after_lease_expiry_does_not_clobber_the_ledger(env_batch, monkeypatch):
    """复审 N-4 的真实形状：单件跑过租约时长，第二个执行器按 CAS 合法接管。

    这里不是手工把台账改成不可达状态，而是把"时间过去了"造实在：A 预览第一件之后，
    批次租约已过期（等价于这份原件真跑了十分钟），B 通过既有 CAS 接管并把整批跑完。
    A 在件内续租时发现所有权已走，必须**立刻停手**：既不写台账（接管者已经落定的事实
    不能被"失败"覆盖），也不能让库内题数与台账合计分叉。
    """
    maker, corpus, _calls, _mp = env_batch
    batch = await _create(maker, corpus, request_id='n4a' + '0' * 29)
    original_preview = worker.smart_doc_import
    state = {'took_over': False}

    # 真实预览每次都开一个新会话（uuid4），接管者重新预览拿到的是新 id。
    # 夹具的罐头预览按文件名派生 id，直接用它会让两次预览撞在同一个主键上，
    # 于是测到的是主键冲突而不是停手语义。
    def parse_with_fresh_session(path, filename=''):
        preview = canned_preview(filename)
        preview['session_id'] = uuid4().hex
        return preview

    monkeypatch.setattr(parser_module.smart_doc_parser, 'parse', parse_with_fresh_session)

    async def slow_then_takeover(upload, user):
        preview = await original_preview(upload, user)
        if not state['took_over']:
            state['took_over'] = True
            async with maker() as db:
                row = await db.get(ImportBatch, batch.id)
                row.lease_until = (datetime.now(timezone.utc).replace(tzinfo=None)
                                   - timedelta(minutes=1))
                await db.commit()
            await worker.run_batch(batch.id, generation='t' * 32)
        return preview

    monkeypatch.setattr(worker, 'smart_doc_import', slow_then_takeover)
    try:
        with pytest.raises(worker.LostOwnership):
            await worker.run_batch(batch.id, generation='g' * 32)
    finally:
        monkeypatch.setattr(worker, 'smart_doc_import', original_preview)

    rows = await _rows(maker, batch.id)
    by_rel = {row.rel_path: row for row in rows}
    assert by_rel[A1].status == 'imported', (by_rel[A1].status, by_rel[A1].error_message)
    assert by_rel[A1].error_code is None, '接管者已入库的件不得被失去所有权的执行器判成失败'
    assert by_rel[A2].status == 'imported'
    assert by_rel[PAPER].skip_code == 'version_policy'
    assert await _question_count(maker) == sum(
        row.imported_questions for row in rows if row.status == 'imported'), \
        '库内题数必须等于台账合计，否则就是接管与停手两条路互相覆盖'


# ---------------------------------------------------------------- C-2 pair_merge

async def test_pair_merge_policy_is_rejected_until_merge_exists(env_batch):
    """合并没实现之前必须拒绝：pair_target 进执行队列会双份入库。"""
    maker, corpus, _calls, _mp = env_batch
    with pytest.raises(BadRequestError, match='pair_merge'):
        await _create(maker, corpus, request_id='c2a' + '0' * 29, policy='pair_merge')


@pytest.mark.asyncio
async def test_planner_still_marks_pair_target_for_future_use(tmp_path):
    corpus = tmp_path / 'corpus'
    write_corpus(corpus, {PAPER: docx_bytes('x'), A1: docx_bytes('y')})
    items = planner.plan_batch(corpus, patterns=('*.docx',),
                               source_version_policy='pair_merge')
    decisions = {item.rel_path: item for item in items}
    assert decisions[PAPER].policy_decision == 'pair_target'
    assert decisions[PAPER].paired_with == A1


# ---------------------------------------------------------------- C-3 backup 参数

@pytest.mark.asyncio
async def test_backup_is_not_an_http_parameter():
    spec = app.openapi()
    path = next(key for key in spec['paths'] if key.endswith('/imports/smart-doc/confirm'))
    params = [item['name'] for item in spec['paths'][path]['post'].get('parameters', [])]
    assert 'backup' not in params, f'backup 仍可被调用方传入：{params}'
    import inspect
    assert 'backup' not in inspect.signature(api.smart_doc_confirm).parameters
    assert hasattr(api, 'confirm_document_session')


# ---------------------------------------------------------------- I-4 幂等键语义

async def test_same_request_id_with_different_params_is_rejected(env_batch):
    maker, corpus, _calls, _mp = env_batch
    await _create(maker, corpus, request_id='f1a' + '0' * 29)
    with pytest.raises(BadRequestError, match='参数'):
        await _create(maker, corpus, request_id='f1a' + '0' * 29, policy='paper_only')


# ---------------------------------------------------------------- I-5 同字节重复

async def test_duplicate_bytes_in_corpus_still_create_a_batch(env_batch):
    maker, corpus, _calls, _mp = env_batch
    write_corpus(corpus, {TWIN: (corpus / A1).read_bytes()})
    batch = await _create(maker, corpus, request_id='d1a' + '0' * 29)
    rows = await _rows(maker, batch.id)
    # 一行一份原件（件数诚实），副本行被聚合成 skip_code=duplicate_bytes 并指向原件，
    # 但绝不能再执行一次导入（否则同字节会双份入库）。
    assert len(rows) == 4
    twin = [row for row in rows if row.skip_code == 'duplicate_bytes']
    assert len(twin) == 1 and twin[0].status == 'skipped'
    assert twin[0].paired_with == A1
    assert [row for row in rows if row.rel_path == A1][0].status == 'pending'
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    assert summary.succeeded == 2, '副本不得第二次入库'


# ---------------------------------------------------------------- I-6 上限与线程

async def test_create_rejects_oversized_plan(env_batch, monkeypatch):
    maker, corpus, _calls, _mp = env_batch
    monkeypatch.setattr(service, 'MAX_PLAN_ITEMS', 2)
    with pytest.raises(BadRequestError, match='上限'):
        await _create(maker, corpus, request_id='t1a' + '0' * 29)


async def test_planning_runs_off_the_event_loop(env_batch, monkeypatch):
    maker, corpus, _calls, _mp = env_batch
    threads = []
    original = service.plan_batch

    def spy(*args, **kwargs):
        threads.append(threading.current_thread() is not threading.main_thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(service, 'plan_batch', spy)
    await _create(maker, corpus, request_id='t1b' + '0' * 29)
    assert threads == [True], '规划是整盘 IO，必须在事件循环之外'


# ---------------------------------------------------------------- I-7/I-8 台账可信

async def test_batch_counters_and_elapsed_are_persisted(env_batch):
    maker, corpus, _calls, _mp = env_batch
    batch = await _create(maker, corpus, request_id='n1a' + '0' * 29)
    await worker.run_batch(batch.id, generation='g' * 32)
    row = await _batch(maker, batch.id)
    assert row.succeeded_items == 2
    assert row.skipped_items == 1
    assert row.failed_items == 0
    assert row.questions_expected == 4
    assert row.questions_imported == 4
    assert row.questions_skipped == 0
    rows = await _rows(maker, batch.id)
    assert all(row.elapsed_sec >= 0 for row in rows)
    assert any(row.elapsed_sec > 0 for row in rows), '单份耗时是吞吐估算的唯一输入'


async def test_rejected_file_still_records_preview_count(env_batch, monkeypatch):
    """预览成功、确认阶段被整件拒：预览过的题数必须仍留在台账里（复审 I-8）。"""
    maker, corpus, _calls, _mp = env_batch
    original_confirm = worker.confirm_document_session

    async def refusing(body, user, **kwargs):
        raise BadRequestError('Word合并来源题号不完整，已停止生成预览')

    monkeypatch.setattr(worker, 'confirm_document_session', refusing)
    batch = await _create(maker, corpus, request_id='n2a' + '0' * 29)
    await worker.run_batch(batch.id, generation='g' * 32)
    monkeypatch.setattr(worker, 'confirm_document_session', original_confirm)

    rows = await _rows(maker, batch.id)
    rejected = [row for row in rows if row.skip_code == 'structure']
    assert len(rejected) == 2, [(row.skip_code, row.error_code) for row in rows]
    for row in rejected:
        assert row.preview_questions == 2, '预览过的题数不能因为整件被拒就从台账里蒸发'
        assert row.skipped_questions == 2
        assert row.row_skip_codes, '逐行原因码要落表，报告才有输入'
