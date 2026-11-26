"""Short transactions own admission and task transitions, never rendering."""
from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import json
from uuid import uuid4
from sqlalchemy import func, select, text, update
from app.config import settings
from app.exceptions import ConflictError, NotFoundError, QueueFullError, ServiceUnavailableError, ValidationError
from app.models.export_task import ExportTask
from app.models.export_task_admission import ExportTaskAdmission
from app.schemas.common import PaginatedData
from app.schemas.export_task import ExportTaskView
from app.services.export_tasks.contracts import ExportTaskClaim, ExportTaskLimits
from app.services.exporters.render_error import RENDER_MESSAGES

ACTIVE = ('queued', 'running', 'cancelling')


def task_view(task):
    return ExportTaskView(**{name: getattr(task, name) for name in ExportTaskView.model_fields if name != 'can_download'})


def canonical_parameters(payload):
    parameters = payload.model_dump(mode='json', exclude={'request_id'}, exclude_none=True)
    selection = parameters['selection']
    if 'question_ids' in selection:
        selection['question_ids'] = sorted(set(selection['question_ids']))
    filters = selection.get('filters', {})
    if isinstance(filters.get('difficulty'), int):
        filters['difficulty'] = [filters['difficulty']]
    for name in ('difficulty', 'tag_ids'):
        if isinstance(filters.get(name), list):
            filters[name] = sorted(set(filters[name]))
    return parameters


def fingerprint(payload):
    encoded = json.dumps(canonical_parameters(payload), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


class ExportTaskRepository:
    def __init__(self, session_factory, limits=None):
        self.session_factory = session_factory
        self.limits = limits or ExportTaskLimits.from_settings(settings)

    @asynccontextmanager
    async def transaction(self):
        async with self.session_factory() as db:
            if db.bind.dialect.name == 'sqlite':
                await db.execute(text('BEGIN IMMEDIATE'))
            else:
                await db.begin()
            try:
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def _find_request(self, db, user_id, payload):
        task = (await db.execute(select(ExportTask).where(
            ExportTask.user_id == user_id, ExportTask.request_id == payload.request_id.hex
        ))).scalar_one_or_none()
        if task is not None and task.request_fingerprint != fingerprint(payload):
            raise ConflictError('请求 ID 已用于不同导出参数，请重新创建请求')
        return task

    async def _lock_admission(self, db):
        from app.services.image_lifecycle import fence
        await fence(db)
        stmt = select(ExportTaskAdmission).where(ExportTaskAdmission.id == 1)
        if db.bind.dialect.name == 'mysql':
            stmt = stmt.with_for_update()
        elif db.bind.dialect.name != 'sqlite':
            raise ServiceUnavailableError('当前数据库不支持导出任务准入')
        if (await db.execute(stmt)).scalar_one_or_none() is None:
            raise ServiceUnavailableError('导出任务迁移未完成，请检查准入锁种子')

    async def find_request(self, user_id, payload):
        async with self.session_factory() as db:
            return await self._find_request(db, user_id, payload)

    async def enqueue(self, user_id, username, payload, question_ids, generation, now):
        async with self.transaction() as db:
            await self._lock_admission(db)
            existing = await self._find_request(db, user_id, payload)
            if existing is not None:
                return existing
            count_stmt = select(func.count()).select_from(ExportTask).where(ExportTask.status.in_(ACTIVE))
            total = (await db.execute(count_stmt)).scalar_one()
            owner_total = (await db.execute(count_stmt.where(ExportTask.user_id == user_id))).scalar_one()
            if total >= self.limits.max_active or owner_total >= self.limits.max_active_per_user:
                raise QueueFullError('导出队列已满，请等待现有任务完成')
            task = ExportTask(
                id=uuid4().hex, user_id=user_id, username=username,
                request_id=payload.request_id.hex, request_fingerprint=fingerprint(payload),
                format=payload.format, watermark=payload.watermark,
                parameters=canonical_parameters(payload), question_ids=list(question_ids),
                total_count=len(question_ids), runtime_generation=generation,
                created_at=now, expires_at=now + timedelta(seconds=self.limits.queue_ttl_seconds),
            )
            db.add(task)
            await db.flush()
            return task

    async def _owned(self, db, user_id, task_id, lock=False):
        stmt = select(ExportTask).where(ExportTask.id == task_id, ExportTask.user_id == user_id)
        if lock:
            stmt = stmt.with_for_update()
        task = (await db.execute(stmt)).scalar_one_or_none()
        if task is None:
            raise NotFoundError('导出任务不存在')
        return task

    async def get_owned(self, user_id, task_id):
        async with self.session_factory() as db:
            return await self._owned(db, user_id, task_id)

    async def list_owned(self, user_id, page, page_size):
        if page < 1 or not 1 <= page_size <= 50:
            raise ValidationError('分页范围无效，每页最多 50 条')
        async with self.session_factory() as db:
            stmt = select(ExportTask).where(ExportTask.user_id == user_id)
            total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
            tasks = (await db.execute(stmt.order_by(ExportTask.created_at.desc(), ExportTask.id)
                                     .offset((page - 1) * page_size).limit(page_size))).scalars()
            return PaginatedData[ExportTaskView](items=[task_view(task) for task in tasks], total=total,
                                                page=page, page_size=page_size)

    async def claim_next(self, generation, now):
        async with self.transaction() as db:
            await self._lock_admission(db)
            await db.execute(update(ExportTask).where(ExportTask.status == 'queued', ExportTask.expires_at <= now)
                             .values(status='expired', phase='expired', finished_at=now, error_code='queue_expired',
                                     error_message='排队已超时，请重新创建'))
            running = (await db.execute(select(func.count()).select_from(ExportTask)
                                        .where(ExportTask.status.in_(('running', 'cancelling'))))).scalar_one()
            if running:
                return None
            task = (await db.execute(select(ExportTask).where(ExportTask.status == 'queued',
                ExportTask.runtime_generation == generation).order_by(ExportTask.created_at, ExportTask.id)
                .limit(1).with_for_update())).scalar_one_or_none()
            if task is None:
                return None
            task.claim_token = uuid4().hex
            task.status = 'running'
            task.phase = 'reading'
            task.started_at = now
            return ExportTaskClaim(task_id=task.id, claim_token=task.claim_token,
                user_id=task.user_id, username=task.username, question_ids=tuple(task.question_ids),
                format=task.format, watermark=task.watermark, runtime_generation=generation, started_at=now)

    async def request_cancel(self, user_id, task_id, now):
        async with self.transaction() as db:
            task = await self._owned(db, user_id, task_id, lock=True)
            if task.status == 'queued':
                task.status = 'cancelled'
                task.phase = 'cancelled'
                task.cancel_requested_at = now
                task.finished_at = now
            elif task.status == 'running':
                task.status = 'cancelling'
                task.phase = 'cancelling'
                task.cancel_requested_at = now
            elif task.status not in ('cancelled', 'cancelling'):
                raise ConflictError('任务已结束，不能取消')
            await db.flush()
            return task_view(task)

    async def finish(self, claim, status, result, error_code, now):
        if status not in ('succeeded', 'failed', 'cancelled', 'timed_out'):
            raise ValidationError('非法的导出终态')
        allowed = ('running',) if status == 'succeeded' else ('running', 'cancelling')
        async with self.transaction() as db:
            conditions = (ExportTask.id == claim.task_id, ExportTask.claim_token == claim.claim_token,
                          ExportTask.runtime_generation == claim.runtime_generation, ExportTask.status.in_(allowed))
            if (await db.execute(select(ExportTask.id).where(*conditions).with_for_update())).scalar_one_or_none() is None:
                return False
            if status == 'succeeded' and result is None:
                raise ValidationError('成功任务必须有已发布文件')
            values = dict(status=status, phase=status, finished_at=now,
                          expires_at=now + timedelta(seconds=self.limits.result_ttl_seconds),
                          error_code=error_code, error_message=(RENDER_MESSAGES.get(
                              error_code, '导出未完成，请重新创建') if error_code else None))
            if result is not None and status == 'succeeded':
                values.update(result_relative_name=result.relative_name, result_filename=result.filename,
                              result_content_type=result.content_type, result_size_bytes=result.size_bytes,
                              result_sha256=result.sha256, processed_count=len(claim.question_ids))
            changed = await db.execute(update(ExportTask).where(*conditions).values(**values))
            return changed.rowcount == 1

    def _claim_conditions(self, claim):
        return (ExportTask.id == claim.task_id, ExportTask.claim_token == claim.claim_token,
                ExportTask.runtime_generation == claim.runtime_generation)

    async def request_stop(self, claim, reason, now):
        async with self.transaction() as db:
            changed = await db.execute(update(ExportTask).where(*self._claim_conditions(claim),
                ExportTask.status == 'running').values(status='cancelling', phase='cancelling',
                    cancel_requested_at=now, error_code=reason))
            return changed.rowcount == 1

    async def update_progress(self, claim, progress):
        order = {'reading': 0, 'rendering': 1, 'finalizing': 2}
        async with self.transaction() as db:
            task = (await db.execute(select(ExportTask).where(*self._claim_conditions(claim))
                                     .with_for_update())).scalar_one_or_none()
            if task is None or task.status != 'running':
                return False
            if (progress.total_count != task.total_count or progress.processed_count < task.processed_count
                or order[progress.phase] < order.get(task.phase, 0)):
                raise ValidationError('工作进程进度无效')
            task.phase = progress.phase
            task.processed_count = progress.processed_count
            return True

    async def recover(self, generation, now):
        async with self.transaction() as db:
            await self._lock_admission(db)
            tasks = list((await db.execute(select(ExportTask).order_by(ExportTask.id).with_for_update())).scalars())
            for task in tasks:
                code = None
                if task.status in ('running', 'cancelling'):
                    code = 'worker_interrupted'
                elif task.status == 'queued' and task.runtime_generation != generation:
                    code = 'generation_changed'
                if code:
                    task.status = task.phase = 'failed'
                    task.error_code, task.error_message, task.finished_at = code, '导出已中断，请重新创建', now
                elif task.status == 'queued' and task.expires_at <= now:
                    task.status = task.phase = 'expired'
                    task.error_code, task.finished_at = 'queue_expired', now
                elif task.status == 'succeeded' and (task.runtime_generation != generation or task.expires_at <= now):
                    task.status = task.phase = 'expired'
            await db.flush()
            return tasks

    async def invalidate_result(self, task_id, now):
        async with self.transaction() as db:
            await db.execute(update(ExportTask).where(ExportTask.id == task_id,
                ExportTask.status == 'succeeded').values(status='expired', phase='expired', expires_at=now))

    async def revoke_after_restore(self, generation, now):
        async with self.transaction() as db:
            await self._lock_admission(db)
            await db.execute(update(ExportTask).where(ExportTask.status.in_(ACTIVE)).values(
                status='failed', phase='failed', error_code='database_restored',
                error_message='数据库已还原，请重新创建导出', finished_at=now,
                expires_at=now, runtime_generation=generation))
            await db.execute(update(ExportTask).where(ExportTask.status == 'succeeded').values(
                status='expired', phase='expired', expires_at=now, runtime_generation=generation))

    async def expire_and_prune(self, now):
        from sqlalchemy import delete
        async with self.transaction() as db:
            await db.execute(update(ExportTask).where(ExportTask.status == 'succeeded', ExportTask.expires_at <= now)
                             .values(status='expired', phase='expired'))
            await db.execute(update(ExportTask).where(ExportTask.status == 'queued', ExportTask.expires_at <= now)
                             .values(status='expired', phase='expired', finished_at=now, error_code='queue_expired'))
            candidates = list((await db.execute(select(ExportTask.id).where(~ExportTask.status.in_(ACTIVE),
                ExportTask.status != 'succeeded').order_by(ExportTask.id))).scalars())
            await db.execute(delete(ExportTask).where(~ExportTask.status.in_(ACTIVE),
                ExportTask.finished_at < now - timedelta(seconds=self.limits.record_ttl_seconds)))
            return candidates

    async def retained_file_ids(self):
        async with self.session_factory() as db:
            return set((await db.execute(select(ExportTask.id).where(ExportTask.status.in_((*ACTIVE, 'succeeded'))))).scalars())
