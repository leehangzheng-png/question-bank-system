"""认证 API — 登录与用户信息。"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.limiter import limiter
from app.services.password_work import run_password_work
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    LoginResponse,
    TokenResponse,
    UserInfo,
)
from app.schemas.common import ApiResponse
from app.api.route_commit import CommitRoute
from app.services.auth_service import (
    verify_password,
    create_access_token,
    get_token_expires_in,
)

router = APIRouter(route_class=CommitRoute)


@router.post("/login", response_model=ApiResponse[LoginResponse])
@limiter.shared_limit("5/minute", scope="password-login")
async def login(request: Request, body: LoginRequest, db: AsyncSession = Depends(get_db)):
    """用户登录，返回 JWT 令牌。

    Args:
        body: 用户名和密码。

    Returns:
        JWT 访问令牌 + 用户信息。
    """
    result = await db.execute(
        select(User).where(User.username == body.username)
    )
    user = result.scalar_one_or_none()

    if user is None or not await run_password_work(verify_password, body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    access_token = create_access_token(data={"sub": user.username, "role": user.role})
    expires_in = get_token_expires_in()

    return ApiResponse.ok(
        data=LoginResponse(
            token=TokenResponse(
                access_token=access_token,
                token_type="bearer",
                expires_in=expires_in,
            ),
            user=UserInfo.model_validate(user),
        ),
        msg="登录成功",
    )


@router.get("/me", response_model=ApiResponse[UserInfo])
async def get_me(current_user: User = Depends(get_current_user)):
    """获取当前登录用户信息。

    需要在 Authorization Header 中提供有效的 Bearer Token。
    """
    return ApiResponse.ok(data=UserInfo.model_validate(current_user))
