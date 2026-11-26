"""批次台账的创建与查询。执行编排在 `worker.py`，本模块不写题目。

幂等语义：同一 `(user_id, request_id)` 重复提交必须返回既有批次（表上有唯一键），
不重新规划、不重复排队；指纹不同但 request_id 相同视为客户端错误，由 API 层拒绝。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import BadRequestError
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.subject import Subject
from app.models.user import User
from app.services.import_batch.planner import plan_batch

NON_PLANNED_CODES = {
    'skip_version': 'version_policy',
    'skip_container': 'container',
    # 合并语义尚未实现（复审 C-2）：pair_target 绝不进执行队列，
    # 否则同一道题会以解析版与原卷版各入一次，违反 spec §4.3"绝不双份都入"。
    'pair_target': 'pair_merge_not_implemented',
    'duplicate_bytes': 'duplicate_bytes',
}
MAX_PLAN_ITEMS = 5000
MAX_PLAN_BYTES = 8 * 1024 ** 3
MAX_SUBJECT_RULES = 500


def _segments(value: str) -> list[str]:
    return [part for part in value.replace('\\', '/').strip('/').split('/') if part]


def match_subject_rule(rel_path: str, subject_map: dict[str, int]) -> tuple[str, int] | None:
    """按 rel_path 做**目录段边界上的最长前缀匹配**，返回命中的规则本身。

    只按整段匹配，所以前缀「培优专题」不会顺手吃掉「培优专题X/…」；多条规则命中同一
    文件时取最长（最具体）的那条。返回命中键是为了让创建时能查出「哪条规则一个文件
    都没命中」——映射键写错目录名时静默落回默认科目，比报错危险得多。
    """
    segments = _segments(rel_path)
    best: tuple[str, int] | None = None
    for prefix, target in subject_map.items():
        parts = _segments(prefix)
        if len(parts) > len(segments) or segments[:len(parts)] != parts:
            continue
        if best is None or len(parts) > len(_segments(best[0])):
            best = (prefix, target)
    return best


def resolve_subject_prefix(rel_path: str, subject_map: dict[str, int]) -> int | None:
    hit = match_subject_rule(rel_path, subject_map)
    return hit[1] if hit else None


def _validate_subject_map(subject_map: dict[str, int], subject_ids: set[int]) -> None:
    if len(subject_map) > MAX_SUBJECT_RULES:
        raise BadRequestError(
            f'科目映射最多 {MAX_SUBJECT_RULES} 条规则，收到 {len(subject_map)} 条；请先按顶层目录合并规则')
    for prefix, target in subject_map.items():
        cleaned = (prefix or '').strip()
        if not cleaned:
            raise BadRequestError('科目映射的路径前缀不能为空')
        if cleaned.replace('\\', '/').startswith('/') or '..' in _segments(cleaned):
            raise BadRequestError(f'科目映射的路径前缀必须位于语料目录内：{prefix!r}')
        if type(target) is not int or target <= 0:
            raise BadRequestError(f'科目映射的科目 ID 无效：{prefix!r} -> {target!r}')
        subject_ids.add(target)


_SKIP_REASONS = {
    'skip_version': '来源版本策略排除：同族已有另一版本',
    'skip_container': '容器不在本轮范围（.doc 需先转换或魔数不符）',
    'pair_target': 'pair_merge 的跨文件合并尚未实现，不独立入库',
    'duplicate_bytes': '与另一原件逐字节相同，已聚合到那一行处理',
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def budget_snapshot() -> dict[str, Any]:
    """批次跑的是哪一档预算，必须可追溯（配额审批前后都会改变结论）。"""
    return {
        'smart_doc_max_images': settings.SMART_DOC_MAX_IMAGES,
        'smart_doc_max_upload_mb': settings.SMART_DOC_MAX_UPLOAD_MB,
        'smart_doc_session_max_mb': settings.SMART_DOC_SESSION_MAX_MB,
        'app_worker_count': settings.APP_WORKER_COUNT,
    }


def fingerprint(*, corpus_root: str, patterns: Iterable[str], source_version_policy: str,
                dedup_scope: str, duplicate_policy: str, subject_id: int,
                tag_ids: Iterable[int], auto_review: bool = True,
                subject_map: dict[str, int] | None = None,
                import_unknown_answers: bool = False) -> str:
    # auto_review 与 subject_map 都必须进指纹：第二轮复审记录过「幂等指纹漏 auto_review」，
    # 但当时只把参数加进签名、没加进 payload，所以同 request_id 改 auto_review 仍会
    # 静默返回旧批次。这里补上，并把 subject_map 一起钉住（改了路由表就是另一个批次）。
    payload = '|'.join([
        str(corpus_root), ','.join(sorted(patterns)), source_version_policy,
        dedup_scope, duplicate_policy, str(subject_id), ','.join(str(t) for t in tag_ids),
        str(bool(auto_review)), str(bool(import_unknown_answers)),
        json.dumps({key: int(value) for key, value in (subject_map or {}).items()},
                   sort_keys=True, separators=(',', ':')),
    ])
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


async def create_batch(db: AsyncSession, *, user: User, corpus_root: str,
                       patterns: tuple[str, ...], source_version_policy: str = 'analysis_only',
                       dedup_scope: str = 'global', duplicate_policy: str = 'skip',
                       subject_id: int, tag_ids: Iterable[int] = (),
                       request_id: str, auto_review: bool = True,
                       subject_map: dict[str, int] | None = None,
                       import_unknown_answers: bool = False) -> ImportBatch:
    """规划并落台账；被策略或容器排除的件在创建时即为 skipped。

    幂等语义：同一 `(user_id, request_id)` 同参数返回既有批次，**不同参数拒绝**
    （复审 I-4：只按 request_id 命中就返回旧批次，会让用户以为改了参数就跑新参数）。
    规划是整盘目录遍历 + 逐文件 SHA-256，必须离开事件循环（复审 I-6），
    并且有件数/字节上限，否则一次误指 `C:\\` 就能饿死本机交互。
    """
    tag_list = list(tag_ids)
    routes = {str(key).strip(): value for key, value in (subject_map or {}).items()}
    subject_ids = {subject_id}
    _validate_subject_map(routes, subject_ids)
    if routes:
        # 科目映射指向不存在的节点时必须在创建时就拒绝：等到跑批中途才失败，
        # 前半批已经入库，映射错误就成了半截事实。
        known = set((await db.execute(
            select(Subject.id).where(Subject.id.in_(sorted(subject_ids))))).scalars())
        missing = sorted(subject_ids - known)
        if missing:
            raise BadRequestError(
                '科目映射里有不存在的科目：' + '、'.join(str(item) for item in missing)
                + '；请先建好科目节点再创建批次')
    if dedup_scope != 'global' or duplicate_policy != 'skip':
        raise BadRequestError(
            '批次的去重范围与重复策略当前恒为 global/skip：文档确认链路没有实现'
            ' subject 作用域或 keep 行为，接受非默认值只会让台账看起来做了它没做的事。')
    if source_version_policy == 'pair_merge':
        raise BadRequestError(
            'pair_merge 的跨文件合并尚未实现：现在启用会让解析版与原卷版各入一次，'
            '违反"绝不双份都入"。请用 analysis_only，合并实现另立任务。')
    digest = fingerprint(corpus_root=corpus_root, patterns=patterns,
                        source_version_policy=source_version_policy,
                        dedup_scope=dedup_scope, duplicate_policy=duplicate_policy,
                        subject_id=subject_id, tag_ids=tag_list, auto_review=auto_review,
                        subject_map=routes, import_unknown_answers=import_unknown_answers)

    existing = (await db.execute(select(ImportBatch).where(
        ImportBatch.user_id == user.id, ImportBatch.request_id == request_id))).scalar_one_or_none()
    if existing is not None:
        if existing.request_fingerprint != digest:
            raise BadRequestError(
                '同一 request_id 已用于不同批次参数；请换一个新的 request_id')
        return existing

    items = await asyncio.to_thread(
        plan_batch, Path(corpus_root), patterns=tuple(patterns),
        source_version_policy=source_version_policy)
    total_bytes = sum(item.size_bytes for item in items)
    if routes:
        # 每条规则都必须至少命中一个文件：映射键必须是**完整的目录段**，写错或写成
        # 半截（「培优」想对上「培优专题」）时会静默不命中，整批悄悄落回默认科目——
        # 这比创建失败危险得多，所以在落台账之前就拒绝。
        hit_prefixes = set()
        for planned in items:
            matched = match_subject_rule(planned.rel_path, routes)
            if matched is not None:
                hit_prefixes.add(matched[0])
        dead = sorted(set(routes) - hit_prefixes)
        if dead:
            raise BadRequestError(
                '科目映射里这些前缀在本目录中一个文件都没命中：'
                + '、'.join(repr(item) for item in dead)
                + '；前缀必须是语料目录内的完整目录段（相对 corpus_root）')
    if len(items) > MAX_PLAN_ITEMS or total_bytes > MAX_PLAN_BYTES:
        raise BadRequestError(
            f'目录规划出 {len(items)} 件 / {total_bytes / 1024 ** 3:.2f} GiB，'
            f'超过批次创建上限（{MAX_PLAN_ITEMS} 件 / '
            f'{MAX_PLAN_BYTES / 1024 ** 3:.0f} GiB）；请缩小范围或分批提交')

    batch = ImportBatch(
        id=secrets.token_hex(16), user_id=user.id, username=user.username,
        request_id=request_id, request_fingerprint=digest,
        status='queued', corpus_root=str(Path(corpus_root)),
        source_version_policy=source_version_policy, dedup_scope=dedup_scope,
        duplicate_policy=duplicate_policy, subject_id=subject_id, tag_ids=tag_list,
        total_items=len(items), budget_snapshot=budget_snapshot(),
        runtime_generation=secrets.token_hex(16), created_at=_utcnow(),
        auto_review=auto_review, subject_map=routes,
        import_unknown_answers=import_unknown_answers,
    )
    db.add(batch)
    for ordinal, planned in enumerate(items, 1):
        excluded = NON_PLANNED_CODES.get(planned.policy_decision)
        db.add(ImportBatchItem(
            batch_id=batch.id, ordinal=ordinal, rel_path=planned.rel_path,
            abs_path=planned.abs_path, sha256=planned.sha256, size_bytes=planned.size_bytes,
            container=planned.container,
            status='skipped' if excluded else 'pending',
            skip_code=excluded,
            skip_reason=_SKIP_REASONS.get(planned.policy_decision),
            policy_decision=planned.policy_decision, paired_with=planned.paired_with,
            # 被策略排除的件不记科目：它根本没进任何科目，记了会让台账像在说谎。
            subject_id=None if excluded else resolve_subject_prefix(planned.rel_path, routes),
        ))
    try:
        await db.commit()
    except IntegrityError:
        # 两个请求同时 miss 后都 INSERT：唯一键兜住，回查既有批次返回。
        await db.rollback()
        raced = (await db.execute(select(ImportBatch).where(
            ImportBatch.user_id == user.id,
            ImportBatch.request_id == request_id))).scalar_one_or_none()
        if raced is None:
            raise
        if raced.request_fingerprint != digest:
            raise BadRequestError('同一 request_id 已用于不同批次参数；请换一个新的 request_id')
        return raced
    return batch


async def get_batch(db: AsyncSession, batch_id: str) -> ImportBatch | None:
    return await db.get(ImportBatch, batch_id)


async def list_items(db: AsyncSession, batch_id: str, *, status: str | None = None,
                     limit: int = 200, offset: int = 0) -> list[ImportBatchItem]:
    query = sa_items(batch_id, status=status).order_by(ImportBatchItem.ordinal).limit(limit).offset(offset)
    return list((await db.execute(query)).scalars().all())


def sa_items(batch_id: str, *, status: str | None = None):
    query = select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
    if status:
        query = query.where(ImportBatchItem.status == status)
    return query
