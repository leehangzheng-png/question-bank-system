"""Validated package imports with one transaction and replay-safe audit receipts."""
import asyncio
import hashlib

from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import noload

from app.database import async_session_factory
from app.exceptions import BadRequestError, ConflictError
from app.models.import_record import ImportRecord
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.schemas.exchange import ExchangePreview
from app.services.backup_service import backup_service
from app.services.exchange_package import read_package
from app.services.export_tasks.async_cleanup import settle
from app.services.image_service import image_service
from app.services.image_lifecycle import fence, register_bound, enqueue_for_recovery, reap
from app.services.import_audit import audit_fields, record_result, source_filename
from app.services.subject_service import subject_service
from app.services.tag_cache import tag_cache


def _prepare(data, filename):
    filename = source_filename(filename)
    if not filename.lower().endswith('.qbank'):
        raise BadRequestError('请选择.qbank题库包')
    package = read_package(data)
    manifest = package.manifest
    view = ExchangePreview(filename=filename, source_fingerprint=hashlib.sha256(data).hexdigest(),
        question_count=len(manifest.questions), subject_count=len(manifest.subjects),
        tag_count=len({name for q in manifest.questions for name in q.tags}),
        image_count=len(manifest.assets), unknown_count=sum(q.answer_status == 'unknown' for q in manifest.questions))
    return package, view


async def preview(data: bytes, filename: str) -> ExchangePreview:
    _, view = await asyncio.to_thread(_prepare, data, filename)
    return view


async def _receipt(db, digest, owner_id, *, lock=False):
    stmt = select(ImportRecord).where(ImportRecord.source_kind == 'exchange',
        ImportRecord.source_digest == digest, ImportRecord.owner_id == owner_id).order_by(
            ImportRecord.created_at.desc(), ImportRecord.id.desc()).limit(1)
    if lock:
        stmt = stmt.with_for_update()
    record = await db.scalar(stmt)
    return record_result(record) if record is not None else None


async def _recover(paths):
    if not paths:
        return
    try:
        # The reclaimer rechecks committed references under the same fence;
        # a lost commit acknowledgement must never remove committed images.
        await enqueue_for_recovery(async_session_factory, paths)
        await reap(async_session_factory, image_service)
    except Exception as exc:
        logger.warning('题库包图片补偿暂不可用，保留资产等待回收: {}', type(exc).__name__)


async def confirm(data: bytes, filename: str, expected_digest: str, owner_id: int) -> dict:
    package, view = await asyncio.to_thread(_prepare, data, filename)
    if view.source_fingerprint != expected_digest:
        raise BadRequestError('文件与预览不一致，请重新预览')
    async with async_session_factory() as db:
        receipt = await _receipt(db, expected_digest, owner_id)
        if receipt is not None:
            return receipt
    backup = await backup_service.create(note=f'题库包导入前备份 - {view.filename}')
    attempted_paths = []
    try:
        async with async_session_factory() as db:
            try:
                await fence(db)
                receipt = await _receipt(db, expected_digest, owner_id, lock=True)
                if receipt is not None:
                    return receipt
                await subject_service._lock_graph(db)
                subject_ids = {}
                pending = {subject.id: subject for subject in package.manifest.subjects}
                while pending:
                    ready = [s for s in pending.values() if s.parent_id is None or s.parent_id in subject_ids]
                    if not ready:
                        raise BadRequestError('科目层级无效')
                    for item in ready:
                        subject = Subject(name=item.name, sort=item.sort, parent_id=subject_ids.get(item.parent_id))
                        db.add(subject)
                        await db.flush()
                        subject_ids[item.id] = subject.id
                        del pending[item.id]
                subject_service.invalidate_tree(db)
                names = sorted({name for q in package.manifest.questions for name in q.tags})
                tags = {tag.name: tag for tag in (await db.scalars(select(Tag).options(noload(Tag.questions))
                    .where(Tag.name.in_(names)).order_by(Tag.id).with_for_update())).all()}
                for name in names:
                    if name not in tags:
                        tags[name] = Tag(name=name)
                        db.add(tags[name])
                if names:
                    tag_cache.changed(db)
                await db.flush()
                saved_assets = {}
                for item in package.manifest.questions:
                    question = Question(type=item.type, subject_id=subject_ids[item.subject_id], difficulty=item.difficulty,
                        content=item.content, options=item.options, answer=item.answer, answer_status=item.answer_status,
                        answer_review_original=item.answer_review_original, explanation=item.explanation, images=[])
                    question.tags = [tags[name] for name in item.tags]
                    question.set_content_hash()
                    db.add(question)
                    await db.flush()
                    for index, digest in enumerate(item.images):
                        if digest not in saved_assets:
                            saved_assets[digest] = await image_service.save_bytes_tracked(
                                package.assets[digest], question.id, index, attempted_paths)
                    question.images = [saved_assets[digest] for digest in item.images]
                await register_bound(db, list(saved_assets.values()))
                record = ImportRecord(filename=view.filename, format='qbank', total_count=view.question_count,
                    success_count=view.question_count, fail_count=0,
                    backup_path=str(backup.path) if backup else None,
                    **audit_fields(owner_id=owner_id, source_digest=expected_digest, source_kind='exchange', backup=backup))
                db.add(record)
                await db.flush()
                result = record_result(record)
                await db.commit()
                return result
            except BaseException:
                try:
                    await settle(db.rollback())
                except BaseException as exc:
                    logger.warning('题库包事务回滚失败: {}', type(exc).__name__)
                raise
    except BaseException as exc:
        await settle(_recover(attempted_paths))
        if isinstance(exc, IntegrityError):
            raise ConflictError('科目、标签或题目约束冲突，导入未完成，请核对后重试') from exc
        raise
