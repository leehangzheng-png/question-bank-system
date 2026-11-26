"""批次用完一份文件就关闭它的草稿并回收暂存图片（设计 §4.2「每份一会话、完成即回收」）。

用户 2026-11-11 决定：批次跑完后，"部分入库"的草稿不再保留 24 小时。

这条决定背后的实测事实：569 份全量跑里 80 份失败，全部来自同一句既有拒绝
「智能文档图片暂存会话数已达上限」。按台账复算，81 份入库中有 45 份是"部分入库"
（合计 102 行被门禁挡下），加上 5 份 no_importable_rows，正好 50 个活会话
= SMART_DOC_TEMP_MAX_SESSIONS 的默认上限；活会话累积到 50 的那一件是 ordinal 382，
第一份失败在 ordinal 384。原因链条是三段既有语义的接缝：

  1. 机器预核验走 document_review.change()，第一次改动就把 expires_at 推到 24 小时；
  2. confirm 只有整份全部行都入库才把会话判为 completed，否则留在 ready；
  3. 只有 completed 的会话才回收 uploads/smart_doc/<id> 目录。

于是每份"部分入库"的原件都占住一个暂存名额 24 小时，而一次全量跑只要 254 秒，
名额永远得不到释放。断言只打在这两处可观察事实上：smart_doc_sessions 行的状态，
以及 uploads/smart_doc 下的目录是否存在。
"""
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from app.config import settings
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.smart_doc_session import SmartDocSession
from app.services.document_image_budget import document_image_budget
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, write_corpus,
)

A = '课堂练习/甲.docx'
B = '课堂练习/乙.docx'
C = '课堂练习/丙.docx'


def _partial(tag: str) -> list[dict]:
    """一行可入库 + 一行答案未知：真实全量跑里 81 份入库中有 45 份就是这个形状。"""
    return [
        {"type": 1, "difficulty": 3, "content_full": f"{tag}：1+1=？",
         "options": ["A. 2", "B. 3"], "answer": "A", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": f"{tag}：求值。",
         "options": None, "answer": "", "explanation": None},
    ]


def _all_unknown(tag: str) -> list[dict]:
    return [{"type": 5, "difficulty": 3, "content_full": f"{tag}：求值。",
             "options": None, "answer": "", "explanation": None}]


def _all_importable(tag: str) -> list[dict]:
    return [
        {"type": 1, "difficulty": 3, "content_full": f"{tag}：1+1=？",
         "options": ["A. 2", "B. 3"], "answer": "A", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": f"{tag}：求值。",
         "options": None, "answer": "3", "explanation": None},
    ]


def _staging_root() -> Path:
    return Path(settings.UPLOAD_DIR).absolute() / 'smart_doc'


def _live_dirs() -> list[str]:
    root = _staging_root()
    if not root.is_dir():
        return []
    return sorted(child.name for child in root.iterdir() if child.is_dir())


async def _run(env, *, names, by_name, request_id, auto_review=True, cap=None):
    maker, corpus, monkeypatch = env
    write_corpus(corpus, {name: docx_bytes(name) for name in names})
    if cap is not None:
        monkeypatch.setattr(settings, 'SMART_DOC_TEMP_MAX_SESSIONS', cap)
    stub_extraction(monkeypatch, by_name, stage=True)
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global',
            duplicate_policy='skip', subject_id=1, tag_ids=[],
            request_id=request_id, auto_review=auto_review)
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    return maker, batch.id, summary


async def _item_with_session(maker, batch_id, rel_path):
    async with maker() as db:
        row = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch_id,
            ImportBatchItem.rel_path == rel_path))).scalar_one()
        session = await db.get(SmartDocSession, row.session_id) if row.session_id else None
    return row, session


async def test_partially_imported_file_closes_its_draft(batch_env):
    """部分入库的件：会话必须离开 ready，暂存目录必须消失。"""
    maker, batch_id, summary = await _run(
        batch_env, names=(A,), by_name={A: _partial('甲')}, request_id='sr01' + '0' * 30)
    row, session = await _item_with_session(maker, batch_id, A)

    assert row.status == 'imported', row.error_message
    assert row.imported_questions == 1 and row.skipped_questions == 1
    assert session is not None and row.session_id
    assert session.status != 'ready', f"批次用完的草稿仍留在 ready: {session.status}"
    assert _live_dirs() == [], f"暂存目录未回收: {_live_dirs()}"
    # 机器预核验不启动 24 小时保留：万一某次回收没跑到，这个会话也会在 30 分钟内
    # 被到期回收，而不是把名额占一整天（P3 全量跑 80 份失败的第二半根因）。
    assert session.expires_at - session.created_at <= timedelta(minutes=31), (
        session.created_at, session.expires_at)
    assert summary.questions_skipped == 1


async def test_file_without_importable_rows_is_released_too(batch_env):
    """整件都进不去时，同样不能把草稿与图片留在盘上。"""
    maker, batch_id, _summary = await _run(
        batch_env, names=(A,), by_name={A: _all_unknown('甲')}, request_id='sr02' + '0' * 30)
    row, session = await _item_with_session(maker, batch_id, A)

    assert row.status == 'skipped' and row.skip_code == 'no_importable_rows'
    assert session is not None and session.status != 'ready'
    assert _live_dirs() == []


async def test_many_partial_files_never_saturate_the_staging_cap(batch_env):
    """这就是 80 份失败的根因回归：名额只剩 2 个，也要连跑 3 份"部分入库"。

    回收没落地时第 3 份会在 document_image_budget 的会话数判据上被挡死，
    台账只能记 internal；回收落地后三份全入库、盘上不留目录。
    """
    _maker, _batch_id, summary = await _run(
        batch_env, names=(A, B, C),
        by_name={A: _partial('甲'), B: _partial('乙'), C: _partial('丙')},
        request_id='sr03' + '0' * 30, cap=2)

    assert summary.succeeded == 3 and summary.failed == 0, (
        summary.succeeded, summary.failed, summary.skipped)
    assert _live_dirs() == []


async def test_manual_review_batch_keeps_the_draft_for_the_reviewer(batch_env):
    """auto_review 关闭时草稿就是交付物本身，必须保持可继续审核的形状。"""
    maker, batch_id, _summary = await _run(
        batch_env, names=(A,), by_name={A: _partial('甲')},
        request_id='sr04' + '0' * 30, auto_review=False)
    row, session = await _item_with_session(maker, batch_id, A)

    assert row.status == 'skipped' and row.skip_code == 'review_required'
    assert session is not None and session.status == 'ready'
    assert _live_dirs() == [row.session_id], '人工审核路径不得提前回收暂存图片'


async def test_staging_quota_rejection_is_not_reported_as_internal(batch_env):
    """被既有的会话数上限挡下不是"内部错误"：台账要看得出这是配额。

    先造一个批次之外的活会话（用户在审核页留下的草稿）把名额占满，再跑一份文件。
    上限拒绝必须带结构化原因码并记为失败；同时批次绝不许回收别人的会话目录。
    """
    maker, corpus, monkeypatch = batch_env
    outsider = uuid4().hex
    monkeypatch.setattr(settings, 'SMART_DOC_TEMP_MAX_SESSIONS', 1)
    with document_image_budget(outsider, 1, new_session=True) as directory:
        (directory / 'img_0.png').write_bytes(b'\x89PNG\r\n\x1a\n')

    _maker, batch_id, summary = await _run(
        batch_env, names=(A,), by_name={A: _all_importable('甲')},
        request_id='sr05' + '0' * 30, cap=1)
    row, session = await _item_with_session(maker, batch_id, A)

    assert row.status == 'failed', (row.status, row.skip_code, row.error_message)
    assert row.error_code == 'staging_quota', row.error_message
    assert '暂存会话数已达上限' in (row.error_message or '')
    assert summary.failed == 1
    async with maker() as db:
        final = await db.get(ImportBatch, batch_id)
    assert final.status == 'failed', final.status
    assert session is None, '被上限挡住时根本不该有会话行'
    assert _live_dirs() == [outsider], '别人的草稿目录不得被批次回收'


def test_staging_rejections_get_their_own_codes():
    """三条暂存拒绝与"繁忙"必须各有各的码，全记 internal 等于没记。"""
    assert worker.classify_failure(
        '智能文档图片暂存会话数已达上限，请清理已失效草稿后重试') == 'staging_quota'
    assert worker.classify_failure(
        '智能文档图片暂存总容量已达上限，请清理已失效草稿后重试') == 'staging_capacity'
    assert worker.classify_failure(
        '智能文档图片暂存单会话容量超过上限，请分批导入') == 'session_capacity'
    assert worker.classify_failure('智能文档暂存繁忙，请稍后重试') == 'staging_busy'
    # 既有判据不能被新规则吃掉：配额类的"图片数量超过上限"仍是 budget
    assert worker.classify_failure(
        '文档图片数量超过上限 100；请分批导入或调整 SMART_DOC_MAX_IMAGES') == 'budget'
