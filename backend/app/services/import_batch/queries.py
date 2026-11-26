"""批次台账的只读视图：API 状态页、条目分页与报告工具共用同一份读取逻辑。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.import_batch import ImportBatch, ImportBatchItem

def _iso(value) -> str | None:
    """UTC 时刻带 Z 输出：naive ISO 串会被浏览器按本地时间解读（复审 Minor 3）。"""
    if value is None:
        return None
    text = value.isoformat()
    return text if text.endswith(('Z', '+00:00')) else text + 'Z'


ITEM_FIELDS = (
    'ordinal', 'rel_path', 'sha256', 'container', 'status', 'policy_decision', 'skip_code',
    'skip_reason', 'error_code', 'error_message', 'preview_questions', 'imported_questions',
    'skipped_questions', 'blocked_rows', 'unknown_answer_rows', 'row_skip_codes',
    'numbering_markers',
    'split_blocks', 'elapsed_sec', 'session_id', 'import_record_id', 'backup_id',
    # 科目路由结果必须出现在台账视图里：报告与人工整改都要知道这份文件进了哪个科目。
    'subject_id',
)


async def batch_view(db: AsyncSession, batch_id: str) -> dict | None:
    batch = await db.get(ImportBatch, batch_id)
    if batch is None:
        return None
    rows = (await db.execute(
        select(ImportBatchItem.status, ImportBatchItem.preview_questions,
               ImportBatchItem.imported_questions, ImportBatchItem.skipped_questions,
               ImportBatchItem.numbering_markers, ImportBatchItem.split_blocks,
               ImportBatchItem.skip_code, ImportBatchItem.elapsed_sec)
        .where(ImportBatchItem.batch_id == batch_id)
    )).all()
    by_skip: dict[str, int] = {}
    for row in rows:
        if row.skip_code:
            by_skip[row.skip_code] = by_skip.get(row.skip_code, 0) + 1
    # 与 resume 端点、worker._claim 同一判据：要么本来就没人认领，要么租约已过期。
    # 崩溃后操作者要看得见"还要等多久"，而不是对着 400 猜。
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lease_free = batch.lease_until is None or batch.lease_until <= now
    can_resume = batch.status in ('queued', 'cancelling', 'cancelled') or (
        batch.status == 'running' and lease_free)
    return {
        'batch_id': batch.id,
        'status': batch.status,
        'lease_until': _iso(batch.lease_until),
        'can_resume': bool(can_resume),
        'corpus_root': batch.corpus_root,
        'source_version_policy': batch.source_version_policy,
        'dedup_scope': batch.dedup_scope,
        'duplicate_policy': batch.duplicate_policy,
        'subject_id': batch.subject_id,
        'subject_map': dict(batch.subject_map or {}),
        'tag_ids': list(batch.tag_ids or []),
        'auto_review': batch.auto_review,
    'import_unknown_answers': bool(batch.import_unknown_answers),
        'budget_snapshot': batch.budget_snapshot,
        'total_items': len(rows),
        'succeeded': sum(1 for row in rows if row.status == 'imported'),
        'skipped': sum(1 for row in rows if row.status == 'skipped'),
        'failed': sum(1 for row in rows if row.status == 'failed'),
        'pending': sum(1 for row in rows if row.status in ('pending', 'running')),
        'questions_expected': sum(row.preview_questions for row in rows),
        'questions_imported': sum(row.imported_questions for row in rows),
        'questions_skipped': sum(row.skipped_questions for row in rows),
        'marker_mismatch': sum(1 for row in rows
                               if row.numbering_markers and row.split_blocks
                               and row.numbering_markers != row.split_blocks),
        'by_skip_code': by_skip,
        'elapsed_sec': round(sum(row.elapsed_sec for row in rows), 1),
        'created_at': _iso(batch.created_at),
        'started_at': _iso(batch.started_at),
        'finished_at': _iso(batch.finished_at),
        'error_code': batch.error_code,
    }


async def batches_view(db: AsyncSession, user_id: int, *, status: str | None = None,
                  limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """批次列表：崩溃/重启后按时间与状态找回批次 id，不靠翻日志。"""
    query = select(ImportBatch).where(ImportBatch.user_id == user_id)
    if status:
        query = query.where(ImportBatch.status == status)
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = (await db.execute(
        query.order_by(ImportBatch.created_at.desc(), ImportBatch.id).limit(limit).offset(offset)
    )).scalars().all()
    return [{'batch_id': row.id, 'status': row.status, 'corpus_root': row.corpus_root,
             'source_version_policy': row.source_version_policy,
             'auto_review': bool(row.auto_review), 'total_items': row.total_items,
             'succeeded': row.succeeded_items, 'skipped': row.skipped_items,
             'failed': row.failed_items,
             'created_at': _iso(row.created_at), 'started_at': _iso(row.started_at),
             'finished_at': _iso(row.finished_at)} for row in rows], total


async def items_view(db: AsyncSession, batch_id: str, *, status: str | None = None,
                     limit: int = 200, offset: int = 0) -> tuple[list[dict], int]:
    query = select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
    if status:
        query = query.where(ImportBatchItem.status == status)
    total = (await db.execute(
        select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = (await db.execute(query.order_by(ImportBatchItem.ordinal).limit(limit).offset(offset))
            ).scalars().all()
    return [{field: getattr(row, field) for field in ITEM_FIELDS} for row in rows], total
