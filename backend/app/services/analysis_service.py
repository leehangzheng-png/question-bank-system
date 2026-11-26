"""Transaction-free inference, fenced version checks and durable replay."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import hashlib
import json
from uuid import uuid4

from loguru import logger
from pydantic import ValidationError
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import raiseload, selectinload

from app.database_errors import is_database_busy
from app.exceptions import AnalysisConflictError, ForbiddenError, NotFoundError, ServiceUnavailableError
from app.models.analysis_draft import AnalysisDraft
from app.models.question import Question
from app.models.question_tag import QuestionTag
from app.models.tag import Tag
from app.models.user import User
from app.schemas.analysis import AnalyzeResult, BatchAnalyzeResult
from app.services.cache_service import CACHE_STATS_OVERVIEW, CACHE_TAG_LIST, cache
from app.services.embedding_service import embedding_service
from app.services.image_lifecycle import fence, now
from app.services.llm_client import LLMError
from app.services.tag_cache import tag_cache

BATCH_TIMEOUT_SECONDS = 120
CLAIM_LEASE_SECONDS = 150
REQUEST_TTL = timedelta(hours=24)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), default=lambda item: item.isoformat(), allow_nan=False).encode()).hexdigest()


def _publish_after_commit(db, question_ids):
    """Register only after application succeeds; a rollback publishes nothing."""
    db.info["_analysis_changed"] = tuple(question_ids)
    def committed(session):
        if session.in_nested_transaction():
            return
        changed = session.info.pop("_analysis_changed", ())
        if changed:
            tag_cache.generation += 1
            cache.delete(CACHE_TAG_LIST)
            cache.delete(CACHE_STATS_OVERVIEW)
            for qid in changed:
                embedding_service.invalidate_question(qid)
    def rolled_back(session, previous):
        if not session.in_transaction():
            session.info.pop("_analysis_changed", None)
    event.listen(db.sync_session, "after_commit", committed)
    event.listen(db.sync_session, "after_soft_rollback", rolled_back)


class AnalysisService:
    def __init__(self, suggest_service):
        self.suggest_service = suggest_service

    async def snapshots(self, db, question_ids, *, lock=False):
        stmt = select(*Question.__table__.columns).where(Question.id.in_(question_ids))
        tags = select(QuestionTag.question_id, QuestionTag.tag_id).where(QuestionTag.question_id.in_(question_ids))
        if lock:
            stmt, tags = stmt.with_for_update(), tags.with_for_update()
        rows = {row["id"]: dict(row) for row in (await db.execute(stmt)).mappings()}
        if set(rows) != set(question_ids):
            raise NotFoundError("所选题目不存在或已删除，请刷新后重新选择")
        tag_ids = {qid: [] for qid in question_ids}
        for qid, tid in (await db.execute(tags)).all():
            tag_ids[qid].append(tid)
        result = []
        for qid in question_ids:
            row = rows[qid]
            if not isinstance(row["content"], str) or (row["options"] is not None and
                (not isinstance(row["options"], list) or any(not isinstance(value, str) for value in row["options"]))):
                raise AnalysisConflictError("历史题目正文或选项格式异常，请先核验修复", "analysis_integrity")
            result.append({"id": qid, "content": row["content"], "qtype": row["type"], "options": row["options"],
                "version": _digest([row, sorted(tag_ids[qid])])})
        return result

    async def infer(self, snapshots):
        try:
            async with asyncio.timeout(BATCH_TIMEOUT_SECONDS):
                results = []
                for item in snapshots:
                    data = await self.suggest_service.analyze(item["content"], item["qtype"], item["options"])
                    try:
                        results.append(AnalyzeResult(question_id=item["id"], **data))
                    except (TypeError, ValidationError):
                        raise LLMError("AI 分析输出不符合结构契约，请重新分析") from None
                return results
        except TimeoutError:
            raise LLMError("AI 批量分析超过总时限，请使用原请求重试") from None

    async def batch(self, factory, identity, body):
        if body.apply and identity.role != "admin":
            raise ForbiddenError("需要管理员权限才能应用题库分析建议")
        try:
            if not body.apply:
                async with factory() as db:
                    snapshots = await self.snapshots(db, body.question_ids)
                return BatchAnalyzeResult(results=await self.infer(snapshots))
            state, snapshots, claim = await self._claim(factory, identity, body)
            if state is not None:
                return state
            if claim is not None:
                try:
                    results = await self.infer(snapshots)
                except BaseException:
                    await self._fail(factory, identity, body, claim)
                    raise
                await self._ready(factory, identity, body, claim, results)
            return await self._apply(factory, identity, body)
        except OperationalError as error:
            if is_database_busy(error):
                raise ServiceUnavailableError("数据库繁忙，请使用原分析请求重试") from None
            raise

    async def _actor(self, db, identity):
        role = (await db.execute(select(User.role).where(User.id == identity.user_id).with_for_update())).scalar_one_or_none()
        if role != "admin":
            raise ForbiddenError("账号权限已变化，无法应用分析建议")

    async def _draft(self, db, identity, body):
        row = (await db.execute(select(AnalysisDraft).where(AnalysisDraft.user_id == identity.user_id,
            AnalysisDraft.request_id == str(body.request_id)).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
        if row is not None:
            if row.fingerprint != _digest(body.model_dump(mode="json", exclude={"request_id"})):
                raise AnalysisConflictError("request_id已用于其他分析参数，请保留原请求或发起新分析", "analysis_request_mismatch")
            if row.expires_at <= now():
                raise AnalysisConflictError("分析请求已过期，请明确发起新的分析", "analysis_expired")
        return row

    def _receipt(self, row, body):
        try:
            result = BatchAnalyzeResult.model_validate(row.receipt)
            if (result.request_id != str(body.request_id) or
                    [item.question_id for item in result.results] != body.question_ids):
                raise ValueError("receipt identity mismatch")
            return result
        except (ValidationError, ValueError):
            raise AnalysisConflictError("分析回执异常，需人工核验，请勿重复应用", "analysis_integrity") from None

    async def _current(self, db, snapshots):
        try:
            current = await self.snapshots(db, [item["id"] for item in snapshots], lock=True)
        except NotFoundError:
            raise AnalysisConflictError("分析期间题目已删除，本批建议未应用，请刷新后重新分析", "analysis_stale") from None
        if [item["version"] for item in current] != [item["version"] for item in snapshots]:
            raise AnalysisConflictError("分析期间题目已修改，本批建议未应用，请刷新后重新分析", "analysis_stale")

    async def _claim(self, factory, identity, body):
        async with factory() as db:
            await fence(db)
            await self._actor(db, identity)
            row = await self._draft(db, identity, body)
            if row is not None:
                if row.status == "applied":
                    return self._receipt(row, body), None, None
                if row.status == "ready":
                    return None, row.snapshots, None
                if row.status == "processing" and row.lease_until is not None and row.lease_until > now():
                    raise AnalysisConflictError("原分析请求正在处理，请稍后使用同一请求重试", "analysis_in_progress", retryable=True)
                if row.status not in ("processing", "failed"):
                    raise AnalysisConflictError("分析草稿状态异常，需人工核验", "analysis_integrity")
                await self._current(db, row.snapshots)
            else:
                snapshots = await self.snapshots(db, body.question_ids, lock=True)
                row = AnalysisDraft(user_id=identity.user_id, request_id=str(body.request_id),
                    fingerprint=_digest(body.model_dump(mode="json", exclude={"request_id"})), snapshots=snapshots,
                    status="processing", created_at=now(), expires_at=now() + REQUEST_TTL)
                db.add(row)
            claim = str(uuid4())
            row.status, row.claim_token, row.lease_until = "processing", claim, now() + timedelta(seconds=CLAIM_LEASE_SECONDS)
            snapshots = row.snapshots
            await db.commit()
            return None, snapshots, claim

    async def _fail(self, factory, identity, body, claim):
        try:
            async with factory() as db:
                await fence(db)
                row = await self._draft(db, identity, body)
                if row is not None and row.status == "processing" and row.claim_token == claim:
                    row.status, row.claim_token, row.lease_until = "failed", None, None
                    await db.commit()
        except Exception:
            logger.warning("AI草稿失败状态未能保存，保留原请求等待租约恢复")

    async def _ready(self, factory, identity, body, claim, results):
        async with factory() as db:
            await fence(db)
            row = await self._draft(db, identity, body)
            if (row is None or row.status != "processing" or row.claim_token != claim
                    or row.lease_until is None or row.lease_until <= now()):
                raise AnalysisConflictError("分析处理权已失效，请使用原请求查询结果", "analysis_claim_lost", retryable=True)
            row.results = [result.model_dump() for result in results]
            row.status, row.claim_token, row.lease_until = "ready", None, None
            await db.commit()

    async def _tag(self, db, name):
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
            stmt = insert(Tag).values(name=name, created_at=now()).on_conflict_do_nothing(index_elements=["name"])
        elif dialect == "mysql":
            from sqlalchemy.dialects.mysql import insert
            stmt = insert(Tag).values(name=name, created_at=now()).on_duplicate_key_update(id=Tag.id)
        else:
            raise RuntimeError("unsupported analysis database")
        await db.execute(stmt)
        return (await db.execute(select(Tag).options(raiseload(Tag.questions)).where(Tag.name == name).with_for_update())).scalar_one()

    async def _apply(self, factory, identity, body):
        async with factory() as db:
            await fence(db)
            await self._actor(db, identity)
            row = await self._draft(db, identity, body)
            if row is not None and row.status == "applied":
                return self._receipt(row, body)
            if row is None or row.status != "ready":
                raise AnalysisConflictError("分析结果尚未就绪，请使用原请求重试", "analysis_not_ready", retryable=True)
            await self._current(db, row.snapshots)
            try:
                results = [AnalyzeResult.model_validate(value) for value in row.results]
                if [value.question_id for value in results] != body.question_ids:
                    raise ValueError("result membership mismatch")
            except (ValidationError, TypeError, ValueError):
                raise AnalysisConflictError("分析草稿结果异常，本批未应用", "analysis_integrity") from None
            applied = 0
            changed = []
            for result in results:
                q = (await db.execute(select(Question).where(Question.id == result.question_id).options(
                    selectinload(Question.tags).raiseload(Tag.questions), raiseload(Question.subject))
                    .with_for_update().execution_options(populate_existing=True))).scalar_one()
                tag_ids = {tag.id for tag in q.tags}
                count = 0
                for name in sorted(result.suggested_tags):
                    tag = await self._tag(db, name)
                    if tag.id not in tag_ids:
                        q.tags.append(tag)
                        tag_ids.add(tag.id)
                        applied += 1
                        count += 1
                if count:
                    q.image_revision += 1
                    q.updated_at = now()
                    changed.append(q.id)
            receipt = BatchAnalyzeResult(results=results, applied_tags=applied, request_id=str(body.request_id))
            row.status, row.receipt = "applied", receipt.model_dump()
            if changed:
                _publish_after_commit(db, changed)
            await db.commit()
            return receipt
