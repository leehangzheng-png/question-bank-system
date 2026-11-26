"""认证依赖注入。"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, raiseload

from app.database import async_session_factory, get_db
from app.models.user import User
from app.services.auth_service import decode_access_token

# ------------------------------------------------------------
# Bearer Token 安全方案
# ------------------------------------------------------------
security = HTTPBearer(auto_error=False)


def _authenticated_username(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未提供认证令牌",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="令牌无效或已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )

    username: str | None = payload.get("sub")
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="令牌格式无效",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return username


async def _load_current_user(
    credentials: HTTPAuthorizationCredentials | None, db: AsyncSession,
) -> User:
    """按统一 JWT 规则加载当前用户。"""
    username = _authenticated_username(credentials)

    result = await db.execute(
        select(User).options(
            load_only(User.id, User.username, User.role, User.created_at, raiseload=True),
            raiseload("*"),
        ).where(User.username == username)
    )
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在或已被删除",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user


@dataclass(frozen=True)
class AIIdentity:
    user_id: int
    username: str
    role: str


async def get_ai_identity(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> AIIdentity:
    """Finish a narrow authentication read before any remote AI operation."""
    import app.database as database
    username = _authenticated_username(credentials)
    async with database.async_session_factory() as db:
        row = (await db.execute(select(User.id, User.username, User.role).where(User.username == username))).one_or_none()
        if row is None:
            raise HTTPException(status_code=401, detail="用户不存在或已被删除", headers={"WWW-Authenticate": "Bearer"})
        return AIIdentity(user_id=row.id, username=row.username, role=row.role)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """从 Authorization Header 提取并验证当前用户。"""

    return await _load_current_user(credentials, db)


async def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """可选认证：有 Token 则返回用户，无 Token 返回 None。

    用于公开端点中可选的用户上下文。
    """
    try:
        return await _load_current_user(credentials, db)
    except HTTPException:
        return None


async def get_admin_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """管理员认证：要求当前用户角色为 admin。

    用于备份还原等破坏性管理端点。
    """
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要管理员权限",
        )
    return current_user


@dataclass(frozen=True)
class AdminIdentity:
    """恢复端点使用的、与数据库会话解耦的管理员身份。"""

    user_id: int
    username: str
    role: str


async def get_admin_identity_for_maintenance(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> AdminIdentity:
    """在短会话中认证管理员，并在路由执行前释放该会话。"""

    async with async_session_factory() as session:
        user = await _load_current_user(credentials, session)
        if user.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="需要管理员权限",
            )
        return AdminIdentity(
            user_id=user.id,
            username=user.username,
            role=user.role,
        )
