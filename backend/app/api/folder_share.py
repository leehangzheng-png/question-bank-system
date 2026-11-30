"""收藏夹公开分享：元信息、密码验证、只读题目列表（答案默认隐藏）。"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.limiter import limiter
from app.models.favorite import FavoriteFolder, FavoriteFolderShare, FavoriteItem
from app.models.question import Question
from app.schemas.common import ApiResponse, PaginatedData
from app.schemas.favorite import (
    FolderShareAccess,
    FolderShareVerify,
    PublicFolderMeta,
    SharedFolderItem,
)
from app.services.auth_service import verify_password
from app.services.folder_share_access import ACCESS_TTL, sign_access, verify_access
from app.services.password_work import run_password_work
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)

TYPE_NAMES = {1: '单选题', 2: '多选题', 3: '判断题', 4: '填空题', 5: '简答题'}


async def _load_share(db: AsyncSession, token: str) -> FavoriteFolderShare:
    share = await db.scalar(select(FavoriteFolderShare).where(FavoriteFolderShare.token == token))
    if share is None:
        raise HTTPException(status_code=404, detail='分享链接不存在或已失效')
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if share.expires_at is not None and share.expires_at < now:
        raise HTTPException(status_code=410, detail='分享链接已过期')
    return share


@router.get('/{token}', response_model=ApiResponse[PublicFolderMeta])
async def folder_meta(token: str, response: Response, db: AsyncSession = Depends(get_db)):
    response.headers['Cache-Control'] = 'private, no-store'
    share = await _load_share(db, token)
    folder = await db.get(FavoriteFolder, share.folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail='收藏夹已被删除')
    count = await db.scalar(select(func.count(FavoriteItem.id)).where(
        FavoriteItem.folder_id == folder.id)) or 0
    share.view_count = (share.view_count or 0) + 1
    need_password = bool(share.password_hash)
    return ApiResponse.ok(data=PublicFolderMeta(
        name=folder.name, note=folder.note, count=int(count),
        password_protected=need_password, expires_at=share.expires_at,
        need_password=need_password))


@router.post('/{token}/verify', response_model=ApiResponse[FolderShareAccess])
@limiter.shared_limit('10/minute', scope='folder-share-verify')
async def verify_folder_share(
    token: str,
    body: FolderShareVerify,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    response.headers['Cache-Control'] = 'private, no-store'
    share = await _load_share(db, token)
    if share.password_hash:
        if not body.password:
            raise HTTPException(status_code=401, detail='请输入访问密码')
        if not await run_password_work(verify_password, body.password, share.password_hash):
            raise HTTPException(status_code=403, detail='密码错误')
    return ApiResponse.ok(data=FolderShareAccess(
        access_token=sign_access(share), expires_in=ACCESS_TTL))


@router.get('/{token}/items', response_model=ApiResponse[PaginatedData[SharedFolderItem]])
async def folder_items(
    token: str,
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    reveal: bool = Query(default=False, description='是否返回答案与解析'),
    access: str | None = Query(default=None, description='密码验证后拿到的访问令牌'),
    db: AsyncSession = Depends(get_db),
):
    response.headers['Cache-Control'] = 'private, no-store'
    share = await _load_share(db, token)
    if share.password_hash and not verify_access(share, access):
        raise HTTPException(status_code=401, detail='需要先验证访问密码')
    folder = await db.get(FavoriteFolder, share.folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail='收藏夹已被删除')
    total = await db.scalar(select(func.count(FavoriteItem.id)).where(
        FavoriteItem.folder_id == folder.id)) or 0
    rows = await db.execute(
        select(FavoriteItem, Question)
        .join(Question, Question.id == FavoriteItem.question_id)
        .where(FavoriteItem.folder_id == folder.id)
        .order_by(FavoriteItem.sort.asc(), FavoriteItem.id.asc())
        .offset((page - 1) * page_size).limit(page_size))
    items = []
    for item, question in rows.all():
        images = [f'/uploads/{ref}' for ref in (question.images or []) if isinstance(ref, str)]
        items.append(SharedFolderItem(
            id=item.id, question_id=question.id, type=question.type,
            type_name=TYPE_NAMES.get(question.type, '未知'),
            content=question.content or '',
            options=list(question.options_list) if question.options_list else None,
            images=images or None, note=item.note, difficulty=question.difficulty,
            answer=question.get_answer_display() if reveal else None,
            explanation=question.explanation if reveal else None,
        ))
    return ApiResponse.ok(data=PaginatedData(items=items, total=int(total), page=page, page_size=page_size))
