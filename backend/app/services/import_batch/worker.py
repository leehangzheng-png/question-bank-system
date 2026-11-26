"""批次执行器：串行、跳过并记台账、断点续跑。

为什么这里 import API 层函数：批量外壳只做**编排**，每份文件必须走与手工导入完全
相同的写入门禁（答案归一化、选项校验、图片租约、确认前备份、幂等 receipt、
审核草稿版本 CAS）。复制那套逻辑会有第二套判据的风险——P2 复审已经证明"两处判据
不一致"是真实缺陷来源。因此这里显式复用 `smart_doc_import` / `smart_doc_confirm`，
并把它们的调用点集中在本文件，任何门禁变化都会在这里立刻暴露。

失败策略（用户已定）：**跳过并记台账**，批次继续；只有备份类与内部错误才把批次
判为 failed。租约 + claim_token 保证同一批次不会被两个执行器同时推进。
"""
from __future__ import annotations

import asyncio
import collections
import io
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from loguru import logger
from sqlalchemy import and_, case, func, or_, select, update

import app.database as database_module
from app.api.imports import (
    SmartDocConfirmRequest,
    confirm_document_session,
    release_document_session,
    smart_doc_import,
)
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.import_record import ImportRecord
from app.models.user import User
from app.services.backup_service import backup_service
from app.services.import_batch.preview_rows import row_decisions


class LostOwnership(RuntimeError):
    """本执行器不再是批次的持有者：立刻停手，不写台账、不确认题目。"""

LEASE_MINUTES = 10
BATCH_BACKUP_EVERY = 20
ITEM_CLAIMED = 'running'
PLANNED_DECISIONS = ('include',)
EXECUTABLE = ('pending', 'running')
# 这些原因码不是"这份文件的内容不合格"，而是产品侧的系统性拒绝：件必须记 failed，
# 让批次以 failed 收尾，不能被算进"跳过并记台账"里看起来像正常结果。
SYSTEMIC_CODES = ('backup', 'internal', 'staging_quota', 'staging_capacity', 'staging_busy')


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def classify_failure(message: str, *, payload: bool = False) -> str:
    """把产品拒绝原文归到台账码；顺序即优先级，暂存配额先于内容类判据。

    暂存类拒绝（document_image_budget）此前一路落到 internal：全量跑 569 份时
    80 份失败在台账里全是 internal，看不出"是名额被占满"还是"程序内部错误"。
    这正是整分支复审 Minor 4 说的"产品拒绝不带结构化 code"第二次咬人。

    payload=True 表示抛的是 PayloadTooLargeError（产品侧的**配额拒绝**，不是程序错误）。
    这类异常在 40 多个地方抛出，逐条枚举文案不现实，所以匹配不上具体判据时兜底成
    payload_quota——配额类绝不允许再落 internal。
    """
    text = message or ''
    if '暂存会话数已达上限' in text:
        return 'staging_quota'
    if '暂存总容量已达上限' in text:
        return 'staging_capacity'
    if '单会话容量超过上限' in text:
        return 'session_capacity'
    if '暂存繁忙' in text:
        return 'staging_busy'
    # 配额族：图片帧数、像素、OCR 页数、上传体积、Office 压缩包条目/展开大小。
    if '图片帧数超过上限' in text:
        return 'frame_quota'
    if '像素超过上限' in text:
        return 'pixel_quota'
    if 'OCR页数上限' in text or '页数超过上限' in text:
        return 'page_quota'
    if '文件大小超过限制' in text or '超过上传预算' in text:
        return 'upload_quota'
    if '压缩包' in text:
        return 'archive_quota'
    if '图片数量超过上限' in text or '体积' in text or '预算' in text:
        return 'budget'
    if '公式' in text:
        return 'formula'
    if 'WMF' in text or 'EMF' in text or '图片预览' in text or '组合图' in text:
        return 'image'
    # 顺序即优先级：切题/编号类拒绝的原文常带"答案区"字样，若先判"答案"
    # 会把结构问题误记成 answer（试点台账里真出现过），所以结构判据提前。
    if ('编号' in text or '题号' in text or '引号' in text or '结构' in text
            or '切题' in text):
        return 'structure'
    if '答案' in text:
        return 'answer'
    if '重复' in text or '已导入' in text:
        return 'dedup'
    if '备份' in text:
        return 'backup'
    if payload:
        # 具体判据都没命中，但它确实是产品抛的配额拒绝：留在配额族里，
        # 不许回落到 internal——那正是复审 Minor 4 与 80 份失败共同指出的坑。
        return 'payload_quota'
    return 'internal'


@dataclass(frozen=True)
class BatchSummary:
    batch_id: str
    status: str
    succeeded: int
    skipped: int
    failed: int
    questions_expected: int
    questions_imported: int
    questions_skipped: int
    by_skip_code: dict[str, int]
    marker_mismatch: int = 0


async def _summarize(db, batch_id: str) -> BatchSummary:
    rows = (await db.execute(sa_items(batch_id))).scalars().all()
    batch = await db.get(ImportBatch, batch_id)
    by_code: dict[str, int] = {}
    for row in rows:
        if row.skip_code:
            by_code[row.skip_code] = by_code.get(row.skip_code, 0) + 1
    # 只统计两边都有观测且不一致的件；抽取层没给观测（0）不算不一致。
    mismatch = sum(1 for row in rows
                   if row.numbering_markers and row.split_blocks
                   and row.numbering_markers != row.split_blocks)
    return BatchSummary(
        batch_id=batch_id, status=batch.status,
        succeeded=sum(1 for row in rows if row.status == 'imported'),
        skipped=sum(1 for row in rows if row.status == 'skipped'),
        failed=sum(1 for row in rows if row.status == 'failed'),
        questions_expected=sum(row.preview_questions for row in rows),
        questions_imported=sum(row.imported_questions for row in rows),
        questions_skipped=sum(row.skipped_questions for row in rows),
        by_skip_code=by_code,
        marker_mismatch=mismatch,
    )


def sa_items(batch_id: str):
    return select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)


async def _claim(batch_id: str, generation: str) -> tuple[str, int]:
    """CAS 领取批次：queued，或租约过期的 running（崩溃后接管）。"""
    claim = secrets.token_hex(16)
    now = _utcnow()
    async with database_module.async_session_factory() as db:
        claimed = await db.execute(
            update(ImportBatch).where(
                ImportBatch.id == batch_id,
                or_(ImportBatch.status == 'queued',
                    and_(ImportBatch.status == 'running', ImportBatch.lease_until < now)),
            ).values(
                status='running', claim_token=claim,
                lease_until=now + timedelta(minutes=LEASE_MINUTES),
                started_at=func.coalesce(ImportBatch.started_at, now),
                runtime_generation=generation,
            )
        )
        if claimed.rowcount != 1:
            raise BadRequestError('批次正在被其他执行器处理，或已结束，请稍后查询状态')
        await db.commit()
        user_id = (await db.execute(select(ImportBatch.user_id).where(
            ImportBatch.id == batch_id))).scalar_one()
    return claim, user_id


async def _next_item(batch_id: str) -> dict[str, Any] | None:
    """取下一件并**先认领**（pending→running）。

    没有这一步，"上一进程崩在确认之后、台账之前"就完全没有可观测事实：
    件仍是 pending，接管者会重新预览、重新确认，造成双份入库（复审 C-1）。
    """
    async with database_module.async_session_factory() as db:
        row = (await db.execute(
            sa_items(batch_id)
            .where(ImportBatchItem.status.in_(EXECUTABLE),
                   ImportBatchItem.policy_decision.in_(PLANNED_DECISIONS))
            .order_by(ImportBatchItem.ordinal).limit(1)
        )).scalar_one_or_none()
        if row is None:
            return None
        ordinal = row.ordinal
        # 批次级租约已经保证同一时刻只有一个执行器推进台账，件级这里只是**记录在飞事实**，
        # 不再做二次 CAS；崩溃后留下的 running 行必须能被接管（否则整批卡死），
        # 真正的双份入库防线是下面的 ImportRecord.source_digest 反查。
        await db.execute(
            update(ImportBatchItem).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.ordinal == ordinal,
            ).values(status=ITEM_CLAIMED)
        )
        await db.commit()
        return {'ordinal': ordinal, 'abs_path': row.abs_path,
                'rel_path': row.rel_path, 'sha256': row.sha256,
                'subject_id': row.subject_id}


async def _batch_state(batch_id: str) -> tuple[str, str]:
    async with database_module.async_session_factory() as db:
        row = (await db.execute(select(ImportBatch.status, ImportBatch.claim_token).where(
            ImportBatch.id == batch_id))).one()
        return row[0], row[1]


async def _mark_unchanged_skip(batch_id: str, ordinal: int, sha256: str) -> bool:
    """已入库且原件字节未变 → 复用旧导入记录，不重复解析、不重复写入。

    判据必须是**产品侧事实**而不是台账事实：崩溃可能发生在"题目与 ImportRecord
    已提交、台账 UPDATE 还没跑"之间，此时台账仍是 pending（复审 C-1）。
    `smart_doc_import` 把文件字节的 SHA-256 落到会话，确认时写进
    `ImportRecord.source_digest`，所以按摘要反查导入记录才是"这份文件已经进去过"的
    权威证据；台账行的比对只作为补充（跨批次重复原件）。
    """
    async with database_module.async_session_factory() as db:
        record = (await db.execute(
            select(ImportRecord.id, ImportRecord.total_count, ImportRecord.success_count)
            .where(ImportRecord.source_digest == sha256,
                   ImportRecord.success_count > 0)
            .order_by(ImportRecord.id.desc()).limit(1)
        )).first()
        if record is not None:
            await db.execute(
                update(ImportBatchItem).where(
                    ImportBatchItem.batch_id == batch_id,
                    ImportBatchItem.ordinal == ordinal,
                ).values(
                    status='imported', skip_code='dedup_unchanged',
                    skip_reason='同一原件（SHA-256）已有成功导入记录，按已完成处理；'
                                'import_record_id 引用的是那条既有记录，不是本批新建',
                    import_record_id=record.id,
                    error_code=None,
                    preview_questions=record.total_count,
                    imported_questions=record.success_count,
                    error_message=None)
            )
            await db.commit()
            return True

        # 复审 N-6：曾经这里有第二条分支——"本行自己已带 import_record_id 就当已完成"。
        # 它不可能命中：`import_record_id` 只与 `status='imported'` 在同一条 UPDATE 里写入，
        # 写了就已经脱离可执行集合。留着的后果是同一条产品事实被记成两种状态，
        # 所以删掉，判据只留"摘要反查"和"跨批次已入库"两条。
        prior = (await db.execute(
            select(ImportBatchItem.import_record_id)
            .where(ImportBatchItem.sha256 == sha256,
                   ImportBatchItem.status == 'imported',
                   ImportBatchItem.import_record_id.is_not(None))
            .where(~((ImportBatchItem.batch_id == batch_id)
                     & (ImportBatchItem.ordinal == ordinal)))
            .limit(1)
        )).first()
        if prior is None:
            return False
        await db.execute(
            update(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id,
                                          ImportBatchItem.ordinal == ordinal).values(
                status='skipped', skip_code='dedup_unchanged',
                skip_reason='同一文件（SHA-256 未变）已有成功入库记录',
                import_record_id=prior[0])
        )
        await db.commit()
    return True


async def _renew(batch_id: str, claim: str) -> bool:
    """续租，并顺便回答"这个批次还是我的吗"。

    复审 N-1/N-4：件级认领只是"在飞事实"，互斥全靠批次租约；所以续租失败
    （token 已被别的执行器换掉）必须当成**失去所有权**立刻退出，而不是继续写台账。
    """
    async with database_module.async_session_factory() as db:
        updated = await db.execute(
            update(ImportBatch).where(ImportBatch.id == batch_id,
                                      ImportBatch.claim_token == claim).values(
                lease_until=_utcnow() + timedelta(minutes=LEASE_MINUTES))
        )
        await db.commit()
    return updated.rowcount == 1


async def _owns(batch_id: str, claim: str) -> bool:
    async with database_module.async_session_factory() as db:
        token = (await db.execute(select(ImportBatch.claim_token).where(
            ImportBatch.id == batch_id))).scalar_one_or_none()
    return token == claim


async def _fail_remaining(batch_id: str, message: str) -> None:
    """备份失败时：当前份与所有还没跑的件都记 failed/backup，不留下"半批未知状态"。"""
    async with database_module.async_session_factory() as db:
        await db.execute(
            update(ImportBatchItem).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.status.in_(EXECUTABLE),
                ImportBatchItem.policy_decision.in_(PLANNED_DECISIONS),
            ).values(status='failed', error_code='backup', error_message=message)
        )
        await db.commit()


def _stamp_file_rejection(counts: dict[str, Any], code: str) -> None:
    """整件被拒时，逐行明细也不能留空。

    否则台账只说"跳过 2 题"，报告却一行都列不出来（复审 I-1/I-8）：
    P4 整改清单要的恰恰是"哪一行、为什么"。
    """
    if counts['preview_questions'] and not counts['row_skip_codes']:
        counts['row_skip_codes'] = {str(index): code
                                    for index in range(1, counts['preview_questions'] + 1)}
        counts['skipped_questions'] = counts['preview_questions']


async def _run_one(batch_id: str, item: dict[str, Any], user: User, subject_id: int,
                   tag_ids: list[int], *, auto_review: bool, import_unknown_answers: bool = False,
                   backup_id: str | None = None, claim: str = '') -> None:
    """一份文件 = 预览 → 机器预核验（与人工审核同一道校验）→ 确认。

    机器预核验走 `document_review.change(mark_reviewed=True)`，与人工点"已核验"
    完全同一函数、同一门槛（答案必须已知、选项必须完整、保真校验必须过），
    差别只有 `reviewed_by=batch:<id>`：台账与草稿都能据此区分机器核验与真人核验。

    两件复审要求的事在这里落地：
      * **异常也带计数**（I-8）：预览成功但整件被拒时，`preview_questions` 仍要落表，
        否则那 N 题既不在"入库"也不在"跳过"，从三栏里蒸发。
      * **逐行原因落表**（I-1）：`row_skip_codes` 记下每一行被谁挡下，
        报告与 P4 整改才有输入，不再只有一堆计数。
      * **用完即回收**（设计 §4.2「每份一会话、完成即回收」）：这份件的台账一落定就结束
        草稿并删掉暂存图片。不回收的后果是实测过的：机器预核验第一次改动草稿就把
        expires_at 推到 24 小时，而 confirm 只在整份全部入库时才判 completed，于是每份
        "部分入库"的原件都占住一个暂存会话名额——569 份全量跑里 45 份部分入库加 5 份
        无可入库行正好 50 个，撞满 SMART_DOC_TEMP_MAX_SESSIONS，之后 80 份全部被挡死。
    """
    from uuid import NAMESPACE_URL, uuid5

    from app.exceptions import BadRequestError as _Bad, PayloadTooLargeError as _TooBig
    from app.services import document_review as review

    started = time.monotonic()
    counts: dict[str, Any] = {'preview_questions': 0, 'numbering_markers': 0,
                              'split_blocks': 0, 'blocked_rows': 0,
                              'unknown_answer_rows': 0, 'row_skip_codes': {}}
    # 预览一旦成功，会话与它的暂存目录就归这份件管；无论走哪条出口都要回收（见 finally）。
    session_id: str | None = None

    async def finish(**values: Any) -> None:
        values.setdefault('elapsed_sec', round(time.monotonic() - started, 2))
        async with database_module.async_session_factory() as db:
            await db.execute(update(ImportBatchItem).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.ordinal == item['ordinal']).values(**values))
            await db.commit()

    try:
        path = Path(item['abs_path'])
        content = await asyncio.to_thread(path.read_bytes)
        upload = UploadFile(file=io.BytesIO(content), filename=path.name)

        preview = (await smart_doc_import(upload, user)).data
        # 复审 N-4：续租原来只在件与件之间发生。一份卡住的原件（大 PDF/OCR）只要
        # 超过 LEASE_MINUTES，租约就在处理**过程中**过期，别的执行器便可合法接管同一件。
        if claim and not await _renew(batch_id, claim):
            raise LostOwnership(f'批次 {batch_id} 的处理权在执行中转移')
        session_id = preview['session_id']
        questions = preview.get('questions') or []
        # 独立观测计数器：字面题号标记数来自抽取层，切块数来自产品切题结果。
        # 二者不一致不改变任何判据，只是把"可能被静默并题"的件挑出来给 P4。
        markers = int((preview.get('extraction') or {}).get('numbering_markers') or 0)
        counts.update({'preview_questions': len(questions), 'numbering_markers': markers,
                       'split_blocks': len(questions)})

        if not questions:
            await finish(status='skipped', skip_code='no_questions',
                         skip_reason='预览没有产出任何题目行', skipped_questions=0, **counts)
            return

        decisions = row_decisions(questions, allow_unknown=import_unknown_answers)
        counts['row_skip_codes'] = {str(d.index): d.code for d in decisions
                                    if d.code != 'ok'}
        blocked = sum(1 for d in decisions if d.code == 'choice_options_missing')
        unknown = sum(1 for d in decisions if d.code == 'answer_unknown')
        uncertain = sum(1 for d in decisions if d.code == 'uncertain')
        counts.update({'blocked_rows': blocked, 'unknown_answer_rows': unknown})

        if not auto_review:
            await finish(status='skipped', skip_code='review_required',
                         skip_reason='批次未开启机器预核验，行级审核需在审核页人工完成',
                         skipped_questions=len(questions), session_id=session_id, **counts)
            return

        importable = [d.index for d in decisions if d.importable]
        # 答案未知的行不进人工核验（审核门禁要求先补答案），但仍随批次入库为待补题。
        reviewed = [d.index for d in decisions if d.importable and d.code != 'answer_unknown']
        if not importable:
            await finish(status='skipped', skip_code='no_importable_rows',
                         skip_reason='预览没有任何可入库行（缺选项 ' + str(blocked)
                                     + '、答案未知 ' + str(unknown)
                                     + '、需人工核验 ' + str(uncertain) + '）',
                         skipped_questions=len(questions), session_id=session_id, **counts)
            return

        rejected = {d.index: d.code for d in decisions if not d.importable}
        async with database_module.async_session_factory() as db:
            row = await review.owned(db, session_id, user)
            for index in reviewed:
                try:
                    await review.change(db, row, review.DocumentDraftReviewRequest(
                        version=row.review_version, index=index),
                        mark_reviewed=True, reviewed_by=f'batch:{batch_id}')
                except (_Bad, _TooBig) as exc:
                    # 审核门禁的产品拒绝（含配额类 PayloadTooLargeError）只影响这一行，
                    # 记进行级明细，不当内部错误、也不牵连其余行。
                    rejected[index] = classify_failure(str(exc), payload=isinstance(exc, _TooBig))
            version = row.review_version
            reviewed = [i for i in reviewed if i not in rejected]
            # 送确认的是"可入库行"：答案未知的行没走人工核验，但仍是本次要入库的题。
            selected = [i for i in importable if i not in rejected]
        if claim and not await _renew(batch_id, claim):
            raise LostOwnership(f'批次 {batch_id} 的处理权在预核验后转移')
        # 审核门禁又挡掉的行要**追加**进明细，不能覆盖掉预览阶段已记录的逐行原因，
        # 否则"预览判得松、审核判得严"的那几行（试点实测 2 行）就从报告里消失。
        counts['row_skip_codes'] = {**counts['row_skip_codes'],
                                    **{str(index): code for index, code in rejected.items()}}

        if not selected:
            codes = collections.Counter(rejected.values())
            await finish(status='skipped',
                         skip_code=codes.most_common(1)[0][0] if codes else 'internal',
                         skip_reason='全部行都未通过审核门禁：'
                                     + '；'.join(f'第{i}题={c}'
                                                for i, c in sorted(rejected.items())[:5]),
                         skipped_questions=len(questions), session_id=session_id, **counts)
            return

        # 幂等键按 (批次, 序号, 摘要) 派生。注意它的**实际作用范围**：
        # 确认侧的 receipt 键是 uuid5(f"doc-review:{session_id}:{request_id}")，
        # 而接管时必然重新预览 → 新 session_id → 旧 receipt 命中不了。
        # 所以这条只在"同一执行器内重复确认同一件"时生效；
        # 跨进程崩溃窗口的唯一防线是上面的 ImportRecord.source_digest 反查。
        # （复审对上一轮"让 receipt 幂等真的为批次服务"的说法提出了证据性反驳，此处按实修正。）
        receipt = uuid5(NAMESPACE_URL, f'batch:{batch_id}:{item["ordinal"]}:{item["sha256"]}'
                        ).hex
        body = SmartDocConfirmRequest(session_id=session_id, selected_indices=selected,
                                      subject_id=subject_id, tag_ids=tag_ids,
                                      review_version=version, request_id=receipt)
        result = await confirm_document_session(
            body, user, backup=False, import_unknown_answers=import_unknown_answers)
        await finish(status='imported', imported_questions=result.data.success,
                     skipped_questions=len(questions) - len(selected),
                     session_id=session_id, import_record_id=result.data.import_id,
                     backup_id=backup_id,
                     skip_code=None, skip_reason=None,
                     error_code=None, error_message=None, **counts)
    except LostOwnership:
        # 失去所有权不是"这份件失败了"：台账事实归接管者写。上一轮复审补了件内续租与
        # LostOwnership，但它从这里抛出后会被下面的兜底 except 当成内部错误吞掉，
        # 反手把接管者**已经落定的行**改写成 failed/internal——"立即停手"其实从未生效。
        # 停手路径只回收自己的暂存会话（见 finally），绝不碰台账。
        raise
    except (_Bad, _TooBig) as exc:
        # 产品拒绝（BadRequestError 与配额类 PayloadTooLargeError）都走结构化判据；
        # 配额类是这份文件的量级属性，记 skipped 而不是 failed，批次继续。
        code = classify_failure(str(exc), payload=isinstance(exc, _TooBig))
        systemic = code in SYSTEMIC_CODES
        _stamp_file_rejection(counts, code)
        await finish(status='failed' if systemic else 'skipped',
                     skip_code=None if systemic else code,
                     skip_reason=None if systemic else str(exc)[:255],
                     error_code=code, error_message=str(exc)[:255], **counts)
    except Exception as exc:  # noqa: BLE001 - 单份异常不得带走整批
        _stamp_file_rejection(counts, 'internal')
        await finish(status='failed', error_code='internal',
                     error_message=f'{type(exc).__name__}: {exc}'[:255], **counts)
    finally:
        # 台账已经落定，这份件的草稿到此为止：结束会话 + 回收暂存图片（§4.2 完成即回收）。
        # 只回收本件自己预览出来的会话；auto_review 关闭的批次不动草稿，那类批次交付的
        # 就是给人在审核页继续处理的会话。回收失败绝不改写已经落定的台账事实。
        if auto_review and session_id:
            try:
                await release_document_session(session_id, user_id=user.id)
            except Exception as exc:  # noqa: BLE001 - 回收失败留给到期回收，不能带走整批
                logger.warning('批次 {} 第 {} 份的草稿回收失败，交给到期回收: {}',
                               batch_id, item['ordinal'], exc)


async def run_batch(batch_id: str, *, generation: str, heartbeat=None) -> BatchSummary:
    # 已结束的批次：再调一次是幂等空转，返回现状即可（resume 可安全重复点）。
    # 仍在被别人持有租约的批次走下面的 CAS 拒绝，不是这里。
    state, _token = await _batch_state(batch_id)
    if state in ('completed', 'failed', 'cancelled'):
        async with database_module.async_session_factory() as db:
            return await _summarize(db, batch_id)

    claim, user_id = await _claim(batch_id, generation)
    async with database_module.async_session_factory() as db:
        user = await db.get(User, user_id)
        batch = await db.get(ImportBatch, batch_id)
        subject_id, tag_ids = batch.subject_id, list(batch.tag_ids or [])
        auto_review = bool(batch.auto_review)
        import_unknown_answers = bool(batch.import_unknown_answers)
    checkpoint: dict[str, Any] | None = None

    while True:
        state, token = await _batch_state(batch_id)
        if token != claim:
            # 别的执行器已经接管（或批次被 resume 重派）：立刻停手，不再写台账。
            logger.warning('批次 {} 的所有权已转移（本机 claim 失效），停止推进', batch_id)
            async with database_module.async_session_factory() as db:
                return await _summarize(db, batch_id)
        if state == 'cancelling':
            await _roll_up(batch_id)
            await _finalize(batch_id, claim, 'cancelled')
            async with database_module.async_session_factory() as db:
                return await _summarize(db, batch_id)

        item = await _next_item(batch_id)
        if item is None:
            break
        if await _mark_unchanged_skip(batch_id, item['ordinal'], item['sha256']):
            if heartbeat is not None:
                await heartbeat()
            await _renew(batch_id, claim)
            continue

        # 备份点：进入新的顶层目录，或距上次备份已满 BATCH_BACKUP_EVERY 份。
        # 备份失败 = 立即停止整批并把剩余件记 failed/backup —— "备份失败即不写入"
        # 的门禁语义在批次模式下不得削弱。
        # 顶层目录 = 第一个路径段；根目录直属文件归到哨兵 '.'，
        # 否则扁平语料里每份文件名都成了"新的顶层目录"，备份点退化成逐份备份（复审 Minor 2）。
        top = item['rel_path'].split('/', 1)[0] if '/' in item['rel_path'] else '.'
        if (checkpoint is None or checkpoint['top'] != top
                or checkpoint['since'] >= BATCH_BACKUP_EVERY):
            try:
                record = await backup_service.create(note=f'批量导入前备份:{top}')
            except Exception as exc:  # noqa: BLE001 - 备份失败必须停批
                await _fail_remaining(batch_id, f'批次备份失败：{type(exc).__name__}'[:255])
                await _roll_up(batch_id)
                await _finalize(batch_id, claim, 'failed', error_code='backup')
                async with database_module.async_session_factory() as db:
                    return await _summarize(db, batch_id)
            checkpoint = {'top': top, 'since': 0,
                          # 台账列是文本；显式转换，避免"看起来相等"的类型不一致。
                          # 语义：backup_id = 该件**写入之前**打的最后一个备份点，
                          # 所以"恢复到某备份点"会丢掉所有 backup_id 等于该点的件
                          # （它们都在快照之后落库）。恢复演练已按此语义实测核对。
                          'backup_id': None if record is None else str(record.id)}
        checkpoint['since'] += 1

        try:
            await _run_one(batch_id, item, user, subject_id if item['subject_id'] is None else item['subject_id'],
                           tag_ids, auto_review=auto_review,
                           import_unknown_answers=import_unknown_answers,
                           backup_id=checkpoint['backup_id'],
                           claim=claim)
        except LostOwnership:
            raise

        if heartbeat is not None:
            await heartbeat()
        await _renew(batch_id, claim)

    await _roll_up(batch_id)
    async with database_module.async_session_factory() as db:
        failed = (await db.execute(select(func.count()).select_from(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch_id, ImportBatchItem.status == 'failed'))).scalar_one()
    await _finalize(batch_id, claim, 'failed' if failed else 'completed')
    async with database_module.async_session_factory() as db:
        return await _summarize(db, batch_id)


async def _roll_up(batch_id: str) -> None:
    """把 items 的事实汇总回批次行：直查库的人、台账页与吞吐估算都读这里。

    复审 N-3：取消路径与备份失败路径以前不汇总，新加的 `GET /imports/batch`
    就会给崩溃后的批次报 0/0/0 —— 恰恰在操作者最需要这些数字的时候说谎。
    """
    async with database_module.async_session_factory() as db:
        row = (await db.execute(
            select(
                func.count().label('total'),
                func.sum(case((ImportBatchItem.status == 'imported', 1), else_=0)),
                func.sum(case((ImportBatchItem.status == 'skipped', 1), else_=0)),
                func.sum(case((ImportBatchItem.status == 'failed', 1), else_=0)),
                func.sum(ImportBatchItem.preview_questions),
                func.sum(ImportBatchItem.imported_questions),
                func.sum(ImportBatchItem.skipped_questions),
            ).where(ImportBatchItem.batch_id == batch_id)
        )).one()
        await db.execute(
            update(ImportBatch).where(ImportBatch.id == batch_id).values(
                total_items=row[0], succeeded_items=row[1] or 0, skipped_items=row[2] or 0,
                failed_items=row[3] or 0, questions_expected=row[4] or 0,
                questions_imported=row[5] or 0, questions_skipped=row[6] or 0)
        )
        await db.commit()


async def _finalize(batch_id: str, claim: str, status: str,
                    error_code: str | None = None) -> None:
    async with database_module.async_session_factory() as db:
        await db.execute(
            update(ImportBatch).where(ImportBatch.id == batch_id,
                                      ImportBatch.claim_token == claim).values(
                status=status, finished_at=_utcnow(), claim_token=None, lease_until=None,
                error_code=error_code)
        )
        await db.commit()


async def cancel_batch(db, batch_id: str, user: User) -> ImportBatch:
    """只置意图位；正在处理的那一份跑完当前边界才停，台账不丢。"""
    batch = await db.get(ImportBatch, batch_id)
    if batch is None or batch.user_id != user.id:
        raise BadRequestError('批次不存在')
    if batch.status in ('completed', 'failed', 'cancelled'):
        return batch
    batch.status = 'cancelling'
    await db.commit()
    return batch
