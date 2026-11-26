"""One database fence governs binding and durable file reclamation across workers."""
from __future__ import annotations
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from loguru import logger
import app.database as database
from app.config import settings
from app.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.models.image_asset import ImageAsset, ImageAssetLock, ImageDraft
from app.models.question import Question
from app.models.export_task import ExportTask
from app.services.asset_paths import existing_image_path
from app.services.image_service import image_service
from app.services.image_validation import validate_image

DRAFT_TTL = timedelta(minutes=30)
WRITE_TTL = timedelta(minutes=5)
UNKNOWN_GRACE = timedelta(hours=24)


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def fence(db):
    """UPDATE locks a seeded singleton until commit, including on SQLite."""
    dialect = db.get_bind().dialect.name
    if dialect == 'sqlite':
        from sqlalchemy.dialects.sqlite import insert
        seed = insert(ImageAssetLock).values(id=1,version=0).on_conflict_do_nothing(index_elements=['id'])
    elif dialect == 'mysql':
        from sqlalchemy.dialects.mysql import insert
        seed = insert(ImageAssetLock).values(id=1,version=0)
        seed = seed.on_duplicate_key_update(id=seed.inserted.id)
    else:
        raise RuntimeError('unsupported asset database')
    try:
        await db.execute(seed)
        await db.execute(update(ImageAssetLock).where(ImageAssetLock.id==1).values(version=ImageAssetLock.version+1))
    except OperationalError as exc:
        if dialect == 'sqlite' and 'locked' in str(exc).lower():
            raise ConflictError('图片资产正在处理，请重试') from exc
        raise


async def references(db, *, lock=True):
    stmt=select(Question.images)
    if lock:
        stmt=stmt.with_for_update()
    rows = (await db.execute(stmt)).all()
    return {path for (images,) in rows for path in (images or []) if isinstance(path,str)}


async def owned_draft(db, identifier, user_id, *, active=True):
    draft = (await db.execute(select(ImageDraft).where(ImageDraft.id==identifier).execution_options(populate_existing=True).with_for_update())).scalar_one_or_none()
    if draft is None:
        raise NotFoundError('图片草稿不存在')
    if draft.user_id != user_id:
        raise ForbiddenError('图片草稿属于其他用户')
    if active and (draft.status != 'active' or draft.expires_at <= now()):
        raise ConflictError('图片草稿已关闭或过期，请重新打开编辑')
    return draft


async def create_draft(db,user_id,question_id,base_updated_at=None,base_revision=None):
    await fence(db)
    question = None
    if question_id is not None:
        question = (await db.execute(select(Question).where(Question.id==question_id).execution_options(populate_existing=True).with_for_update())).scalar_one_or_none()
        if question is None:
            raise NotFoundError('题目不存在')
        if base_revision is not None and base_revision != question.image_revision:
            raise ConflictError('题目已发生变化，请重新打开编辑')
        if base_updated_at is not None and base_updated_at.replace(tzinfo=None) != question.updated_at:
            raise ConflictError('题目已发生变化，请重新打开编辑')
    draft = ImageDraft(id=uuid4().hex,user_id=user_id,question_id=question_id,
        base_updated_at=question.updated_at if question else None,base_revision=question.image_revision if question else None,status='active',created_at=now(),expires_at=now()+DRAFT_TTL)
    db.add(draft)
    await db.flush()
    return draft


async def renew_draft(db,identifier,user_id):
    await fence(db)
    draft = await owned_draft(db,identifier,user_id)
    draft.expires_at = now()+DRAFT_TTL
    await db.flush()
    return draft


async def cancel_draft(db,identifier,user_id):
    await fence(db)
    draft = await owned_draft(db,identifier,user_id,active=False)
    # Closing a saved draft is idempotent; its committed references remain protected.
    if draft.status == 'active':
        draft.status='cancelled'
        await db.execute(update(ImageAsset).where(ImageAsset.draft_id==identifier,ImageAsset.status=='ready').values(lease_until=now()))
    await db.flush()


async def upload(db,identifier,user_id,data,seq):
    # Complete resource validation before reservation or filesystem changes.
    fmt = await asyncio.to_thread(validate_image,data)
    await fence(db)
    draft = await owned_draft(db,identifier,user_id)
    asset_id=uuid4().hex
    path=image_service.byte_asset_path(draft.question_id or 0,seq,fmt,asset_id)
    asset=ImageAsset(path=path,user_id=user_id,draft_id=draft.id,status='writing',
        lease_until=now()+WRITE_TTL,created_at=now(),attempts=0)
    db.add(asset)
    await db.commit()  # Reservation is durable before a worker writes any bytes.
    task=asyncio.create_task(asyncio.to_thread(image_service.save_bytes,data,draft.question_id or 0,seq,'.'+fmt,asset_id))
    cancelled=False
    error=None
    try:
        await asyncio.shield(task)
    except BaseException as exc:
        error=exc
        cancelled=isinstance(exc,asyncio.CancelledError)
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
    await fence(db)
    asset=(await db.execute(select(ImageAsset).where(ImageAsset.path==path).execution_options(populate_existing=True).with_for_update())).scalar_one()
    draft=await owned_draft(db,identifier,user_id,active=False)
    if error is None and asset.status=='writing' and draft.status=='active' and draft.expires_at>now():
        asset.status='ready'
        asset.lease_until=now()
    else:
        asset.status='deleting'
        asset.lease_until=now()
    await db.commit()
    if error is not None:
        raise error
    if asset.status!='ready':
        raise ConflictError('图片草稿已关闭，上传已进入回收队列')
    return path


async def validate_binding(db,paths,user_id,question,draft_id):
    """Call under fence before mutating a Question or consuming its draft."""
    draft=None
    if draft_id:
        draft=await owned_draft(db,draft_id,user_id)
        target=question.id if question else None
        if draft.question_id != target or (question is not None and draft.base_revision != question.image_revision):
            raise ConflictError('题目已发生变化或草稿不属于本题，请重新打开编辑')
    bound=await references(db)
    for path in paths or []:
        asset=(await db.execute(select(ImageAsset).where(ImageAsset.path==path).with_for_update())).scalar_one_or_none()
        if asset is not None and asset.status in ('deleting','deleted','writing'):
            raise ConflictError('图片正在上传或回收，请重试')
        if path in bound:
            continue
        if asset is None or asset.user_id != user_id:
            raise ForbiddenError('不能使用未归属当前用户的未保存图片')
        active=await owned_draft(db,asset.draft_id,user_id)
        if active.question_id != (question.id if question else None):
            raise ConflictError('图片草稿不属于当前题目')
        if draft is not None and active.id != draft.id:
            raise ConflictError('图片属于另一个编辑草稿')
        if question is not None and active.base_revision != question.image_revision:
            raise ConflictError('题目已发生变化，请重新打开编辑')
    return draft


async def consume(db,draft,paths):
    if draft is None:
        return
    draft.status='saved'
    await db.execute(update(ImageAsset).where(ImageAsset.draft_id==draft.id,ImageAsset.status=='ready').values(lease_until=now()))


async def retire_questions(db,ids):
    await db.execute(update(ImageDraft).where(ImageDraft.question_id.in_(ids),ImageDraft.status=='active').values(status='cancelled'))
    # Never unlink here: the enclosing question transaction can still roll back.


async def delete_pending(db,path,user_id):
    await fence(db)
    if path in await references(db):
        raise ConflictError('图片仍被题目引用，请先保存移除图片的修改')
    asset=(await db.execute(select(ImageAsset).where(ImageAsset.path==path).with_for_update())).scalar_one_or_none()
    if asset is None or asset.user_id != user_id:
        raise ForbiddenError('图片不属于当前用户')
    if asset.status=='writing':
        raise ConflictError('图片正在上传')
    asset.status='deleting'
    asset.lease_until=now()
    await db.flush()


def discover(root=None):
    root=root or settings.upload_dir_path
    qroot=root/'q'
    if not qroot.is_dir() or qroot.is_symlink():
        return []
    found=[]
    for folder in qroot.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        for item in folder.iterdir():
            path=item.relative_to(root).as_posix()
            if existing_image_path(root,path) is not None:
                found.append(path)
    return found


async def reap(factory=None,image_store=None):
    """Claim and commit tombstones, then unlink; failures remain retryable."""
    factory=factory or database.async_session_factory
    image_store=image_store or image_service
    files=await asyncio.to_thread(discover,image_store._upload_root)
    claims=[]
    async with factory() as db:
        await fence(db)
        bound=await references(db)
        existing={asset.path:asset for asset in (await db.execute(select(ImageAsset).with_for_update())).scalars()}
        clock=now()
        for path in files:
            if path not in existing:
                asset=ImageAsset(path=path,user_id=None,draft_id=None,status='ready',
                    lease_until=clock+UNKNOWN_GRACE,created_at=clock,attempts=0)
                db.add(asset)
                existing[path]=asset
        # Export workers copy source files from a fixed DB snapshot. Preserve all
        # assets while a task can still hold that snapshot (including cancellation).
        exporting=(await db.execute(select(ExportTask.id).where(ExportTask.status.in_(['queued','running','cancelling'])).limit(1).with_for_update())).first()
        if not exporting:
            drafts={d.id:d for d in (await db.execute(select(ImageDraft).with_for_update())).scalars()}
            for asset in existing.values():
                if asset.path in bound:
                    continue
                draft=drafts.get(asset.draft_id)
                if asset.status=='ready' and draft is not None and draft.status=='active' and draft.expires_at>clock:
                    continue
                if asset.status in ('ready','writing') and asset.lease_until>clock:
                    continue
                if asset.status=='deleted':
                    # A crashed writer may have left bytes after its reservation expired.
                    if asset.path not in files:
                        continue
                asset.status='deleting'
                claims.append(asset.path)
        await db.commit()
    removed=0
    for path in claims:
        # Keep the fence through unlink: imports, saves and another reaper cannot
        # change reference membership between the final check and removal.
        async with factory() as db:
            await fence(db)
            asset=await db.get(ImageAsset,path,populate_existing=True)
            if asset.status!='deleting' or path in await references(db):
                continue
            exporting=(await db.execute(select(ExportTask.id).where(ExportTask.status.in_(['queued','running','cancelling'])).limit(1).with_for_update())).first()
            if exporting:
                continue
            try:
                await complete_thread(image_store.delete,path)
                asset.status='deleted'
                asset.last_error=None
                removed+=1
            except OSError as exc:
                asset.attempts+=1
                asset.last_error=type(exc).__name__
                logger.warning('图片回收暂未完成 path={} error={}',path,type(exc).__name__)
            await db.commit()
    return removed


async def visible(db,path,user_id):
    if path in await references(db, lock=False):
        return True
    asset=await db.get(ImageAsset,path)
    if asset is None or asset.status!='ready' or asset.user_id!=user_id:
        return False
    draft=await db.get(ImageDraft,asset.draft_id)
    return draft is not None and draft.status=='active' and draft.expires_at>now()


async def revoke_after_restore(factory):
    async with factory() as db:
        await fence(db)
        await db.execute(update(ImageDraft).where(ImageDraft.status=='active').values(status='cancelled'))
        bound=await references(db)
        if bound:
            await db.execute(update(ImageAsset).where(ImageAsset.path.in_(bound)).values(status='ready',lease_until=now()))
        await db.commit()


async def enqueue_paths(db,paths):
    """Caller holds fence; exact request-owned failed writes remain retryable."""
    bound=await references(db)
    for path in paths:
        if path in bound:
            continue
        asset=await db.get(ImageAsset,path)
        if asset is None:
            db.add(ImageAsset(path=path,user_id=None,draft_id=None,status='deleting',
                lease_until=now(),created_at=now(),attempts=1,last_error='compensation_failed'))
        elif asset.status!='deleted':
            asset.status='deleting'
    await db.flush()


async def enqueue_for_recovery(factory,paths):
    async with factory() as db:
        await fence(db)
        await enqueue_paths(db,paths)
        await db.commit()


async def register_bound(db,paths):
    for path in paths:
        if await db.get(ImageAsset,path) is None:
            db.add(ImageAsset(path=path,user_id=None,draft_id=None,status='ready',
                lease_until=now(),created_at=now(),attempts=0))
    await db.flush()


async def complete_thread(function,*args,**kwargs):
    task=asyncio.create_task(asyncio.to_thread(function,*args,**kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except Exception as exc:
            logger.warning('取消任务的文件线程结束时失败: {}',type(exc).__name__)
        raise


async def promote_new_images(db,question):
    """Keep temporary q/0 paths out of committed new questions.

    Copies preserve the original protected draft on failed saves. Exclusive
    filenames plus discovery grace recover copies left by a crash/rollback.
    The caller holds the fence; only array paths change, marker slots stay put.
    """
    from app.services.asset_paths import resolve_image_path
    from app.services.image_validation import read_image_limited
    mapping={}
    images=[]
    for index,path in enumerate(question.images or []):
        if not path.startswith('q/0/'):
            images.append(path)
            continue
        if path not in mapping:
            old=await db.get(ImageAsset,path)
            def copy():
                with resolve_image_path(image_service._upload_root,path).open('rb') as source:
                    data=read_image_limited(source)
                return image_service.save_bytes(data,question.id,index)
            saved=await complete_thread(copy)
            db.add(ImageAsset(path=saved,user_id=old.user_id if old else None,
                draft_id=old.draft_id if old else None,status='ready',lease_until=now(),created_at=now(),attempts=0))
            mapping[path]=saved
        images.append(mapping[path])
    if question.images is not None:
        question.images=images
    await db.flush()
