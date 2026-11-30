"""题目分享 API — 生成分享链接、公开查看。"""
import asyncio
import hashlib
import hmac
import re
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.limiter import limiter
from app.services.password_work import run_password_work
from app.exceptions import NotFoundError, ForbiddenError
from app.models.share_link import ShareLink
from app.models.user import User
from app.repositories.question_repo import QuestionRepo
from app.schemas.common import ApiResponse, PaginatedData
from app.services.auth_service import hash_password, verify_password
from app.services.asset_paths import UnsafeImagePath
from app.services.share_images import image_urls, open_shared_image, verify_image_signature
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)
question_repo = QuestionRepo()

TYPE_NAMES = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}


def _managed_share_scope(current_user: User):
    """用户仅管理自己的链接；管理员可接管历史无主链接。"""
    own_links = ShareLink.user_id == current_user.id
    if current_user.role == "admin":
        return or_(own_links, ShareLink.user_id.is_(None))
    return own_links


class CreateShareRequest(BaseModel):
    """创建分享请求。"""
    password: str | None = Field(default=None, max_length=50, description="访问密码（可选）")
    expire_hours: int | None = Field(default=None, ge=1, le=720, description="有效期小时数（可选，最大30天）")


class CreateShareResponse(BaseModel):
    """创建分享响应。"""
    id: int
    token: str
    url: str
    password_protected: bool
    expires_at: str | None = None


class VerifyShareRequest(BaseModel):
    """验证分享密码。"""
    password: str | None = None


class SharedQuestionResponse(BaseModel):
    """公开查看的题目数据。"""
    id: int
    content: str
    type: int
    type_name: str
    options: list[str] | None = None
    answer: str = ""
    explanation: str | None = None
    images: list[str | None] = Field(default_factory=list)
    # 不暴露：tags、subject_name、永久 images 路径
    share_token: str | None = None
    need_password: bool = False


def _hash_password(pwd: str) -> str:
    """bcrypt 哈希（与用户密码同方案）。"""
    return hash_password(pwd)


def _verify_share_password(pwd: str, password_hash: str) -> bool:
    """校验分享密码。

    bcrypt 为主方案；兼容历史版本使用过的无盐 SHA256 哈希。
    """
    if _is_legacy_sha256(password_hash):
        digest = hashlib.sha256(pwd.encode("utf-8")).hexdigest()
        return hmac.compare_digest(digest, password_hash.lower())
    if password_hash.startswith(("$2a$", "$2b$", "$2y$")):
        try:
            return verify_password(pwd, password_hash)
        except ValueError:
            return False
    return False


def _is_legacy_sha256(password_hash: str) -> bool:
    return re.fullmatch(r"[0-9a-fA-F]{64}", password_hash) is not None


def _locked_response(token: str) -> SharedQuestionResponse:
    """密码保护链接未验证时仅返回占位数据，不下发题目内容。"""
    return SharedQuestionResponse(
        id=0,
        content="",
        type=0,
        type_name="",
        options=None,
        answer="",
        explanation=None,
        share_token=token,
        need_password=True,
    )


def _question_response(q, link: ShareLink) -> SharedQuestionResponse:
    """将题目 ORM 对象转为公开查看响应。"""
    return SharedQuestionResponse(
        id=q.id,
        content=q.content,
        type=q.type,
        type_name=TYPE_NAMES.get(q.type, "未知"),
        options=q.options_list if q.options else None,
        answer=q.get_answer_display(),
        explanation=q.explanation,
        images=image_urls(link, q),
        share_token=link.token,
        need_password=False,
    )


async def _get_valid_link(session: AsyncSession, token: str) -> ShareLink:
    """按 token 查找未过期的分享链接。"""
    result = await session.execute(
        select(ShareLink).where(ShareLink.token == token)
    )
    link = result.scalar_one_or_none()

    if not link:
        raise HTTPException(status_code=404, detail="分享链接不存在或已失效")

    if link.expires_at and link.expires_at < datetime.now(timezone.utc).replace(tzinfo=None):
        raise HTTPException(status_code=410, detail="分享链接已过期")

    return link


@router.post("/{question_id}", response_model=ApiResponse[CreateShareResponse])
@limiter.shared_limit("10/minute", scope="password-share-create")
async def create_share(
    request: Request,
    question_id: int,
    body: CreateShareRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """为题目创建分享链接（需登录）。"""
    q = await question_repo.get_by_id(db, question_id)
    if not q:
        raise NotFoundError(f"题目 {question_id} 不存在")

    token = ShareLink.generate_token()
    expires_at = None
    if body.expire_hours:
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=body.expire_hours)

    link = ShareLink(
        user_id=current_user.id,
        question_id=question_id,
        token=token,
        password_hash=await run_password_work(_hash_password, body.password) if body.password else None,
        expires_at=expires_at,
    )
    db.add(link)
    await db.flush()
    await db.refresh(link)

    return ApiResponse.ok(data=CreateShareResponse(
        id=link.id,  # type: ignore[attr-defined]
        token=token,
        url=f"/share/{token}",
        password_protected=bool(body.password),
        expires_at=expires_at.isoformat() if expires_at else None,
    ), msg="分享链接已创建")


@router.get("/{token}", response_model=ApiResponse[SharedQuestionResponse])
async def view_shared_question(token: str, response: Response, session: AsyncSession = Depends(get_db)):
    """公开查看分享的题目（无需登录）。

    如果设置密码，返回 need_password=true，客户端需提交密码验证。
    验证前不返回题目内容和答案。
    """
    response.headers["Cache-Control"] = "private, no-store"
    link = await _get_valid_link(session, token)

    if link.password_hash:
        return ApiResponse.ok(data=_locked_response(token))

    q = await question_repo.get_by_id(session, link.question_id)
    if not q:
        raise HTTPException(status_code=404, detail="题目已被删除")

    # 更新查看次数（get_db 依赖在请求结束时统一提交）
    link.view_count = (link.view_count or 0) + 1

    return ApiResponse.ok(data=_question_response(q, link))


@router.post("/{token}/verify", response_model=ApiResponse[SharedQuestionResponse])
@limiter.shared_limit("10/minute", scope="password-share-verify")
async def verify_share_password(
    token: str, body: VerifyShareRequest, response: Response, request: Request,
    session: AsyncSession = Depends(get_db),
):
    """验证分享密码并返回题目数据。"""
    response.headers["Cache-Control"] = "private, no-store"
    link = await _get_valid_link(session, token)

    if link.password_hash:
        if not body.password:
            raise HTTPException(status_code=401, detail="请输入访问密码")
        if not await run_password_work(
            _verify_share_password, body.password, link.password_hash
        ):
            raise HTTPException(status_code=403, detail="密码错误")
        if _is_legacy_sha256(link.password_hash):
            link.password_hash = await run_password_work(_hash_password, body.password)

    q = await question_repo.get_by_id(session, link.question_id)
    if not q:
        raise HTTPException(status_code=404, detail="题目已被删除")

    return ApiResponse.ok(data=_question_response(q, link))


@router.get("/{token}/images/{index}")
async def view_shared_image(
    token: str, index: int, expires: int = Query(), signature: str = Query(),
    session: AsyncSession = Depends(get_db),
):
    """Read a signed image only while its sharing link remains valid."""
    link = await _get_valid_link(session, token)
    q = await question_repo.get_by_id(session, link.question_id)
    if not q:
        raise HTTPException(status_code=404, detail="题目已被删除")
    if not verify_image_signature(link, q, index, expires, signature):
        raise HTTPException(status_code=403, detail="图片访问地址无效或已过期")
    try:
        stream, media_type = await asyncio.to_thread(open_shared_image, q, index)
    except (UnsafeImagePath, OSError, ValueError):
        raise HTTPException(status_code=404, detail="分享图片不存在")

    async def chunks():
        try:
            while chunk := await asyncio.to_thread(stream.read, 64 * 1024):
                yield chunk
        finally:
            await asyncio.to_thread(stream.close)

    return StreamingResponse(chunks(), media_type=media_type, headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.get("/", response_model=ApiResponse[PaginatedData[CreateShareResponse]])
async def list_all_shares(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
):
    """列出当前用户的所有分享链接（分页）。"""
    count_stmt = (
        select(func.count())
        .select_from(ShareLink)
        .where(_managed_share_scope(current_user))
    )
    total_result = await session.execute(count_stmt)
    total = total_result.scalar() or 0

    offset = (page - 1) * page_size
    stmt = (
        select(ShareLink)
        .where(_managed_share_scope(current_user))
        .order_by(ShareLink.created_at.desc(), ShareLink.id.desc())
        .offset(offset)
        .limit(page_size)
    )
    result = await session.execute(stmt)
    links = result.scalars().all()

    items = [
        CreateShareResponse(
            id=link.id,
            token=link.token,
            url=f"/share/{link.token}",
            password_protected=bool(link.password_hash),
            expires_at=link.expires_at.isoformat() if link.expires_at else None,
        )
        for link in links
    ]
    return ApiResponse.ok(data=PaginatedData(
        items=items, total=total, page=page, page_size=page_size,
    ))


@router.get("/list/{question_id}", response_model=ApiResponse[list[CreateShareResponse]])
async def list_shares(
    question_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
):
    """列出某题的所有分享链接（需登录）。"""
    result = await session.execute(
        select(ShareLink)
        .where(
            ShareLink.question_id == question_id,
            _managed_share_scope(current_user),
        )
        .order_by(ShareLink.created_at.desc(), ShareLink.id.desc())
    )
    links = result.scalars().all()
    return ApiResponse.ok(data=[
        CreateShareResponse(
            id=link.id,
            token=link.token,
            url=f"/share/{link.token}",
            password_protected=bool(link.password_hash),
            expires_at=link.expires_at.isoformat() if link.expires_at else None,
        )
        for link in links
    ])


@router.delete("/{token}", response_model=ApiResponse[None])
async def delete_share(
    token: str,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
):
    """删除分享链接（需登录，仅创建者可删除）。"""
    result = await session.execute(
        select(ShareLink).where(ShareLink.token == token)
    )
    link = result.scalar_one_or_none()
    if not link:
        raise NotFoundError("分享链接不存在")
    if link.user_id != current_user.id and not (
        link.user_id is None and current_user.role == "admin"
    ):
        raise ForbiddenError("无权删除该分享链接")
    await session.delete(link)
    return ApiResponse.ok(msg="已删除")
