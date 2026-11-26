"""认证服务 — 密码哈希、JWT 签发与验证。

密码使用 bcrypt 直接加密（避免 passlib 与新版 bcrypt 的兼容问题）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
from jose import jwt, JWTError

from app.config import settings

# ------------------------------------------------------------
# 密码哈希
# ------------------------------------------------------------


def hash_password(password: str) -> str:
    """对明文密码进行 bcrypt 哈希。

    使用 bcrypt 直接加密，返回标准 $2b$ 前缀哈希。
    """
    password_bytes = password.encode("utf-8")
    # 截断至 72 字节（bcrypt 上限）
    if len(password_bytes) > 72:
        password_bytes = password_bytes[:72]
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password_bytes, salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """验证明文密码是否与哈希匹配。"""
    password_bytes = plain_password.encode("utf-8")
    if len(password_bytes) > 72:
        password_bytes = password_bytes[:72]
    return bcrypt.checkpw(password_bytes, hashed_password.encode("utf-8"))


# ------------------------------------------------------------
# JWT
# ------------------------------------------------------------

def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """签发 JWT 访问令牌。

    Args:
        data: 要编码到令牌中的数据（应包含 'sub' 字段）。
        expires_delta: 过期时间增量，默认使用配置值。

    Returns:
        编码后的 JWT 字符串。
    """
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta
        if expires_delta
        else timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire, "iat": datetime.now(timezone.utc)})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> dict | None:
    """解码并验证 JWT 令牌。

    Args:
        token: JWT 字符串。

    Returns:
        解码后的 payload 字典，验证失败返回 None。
    """
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
        )
        return payload
    except JWTError:
        return None


def get_token_expires_in() -> int:
    """返回令牌过期秒数（用于 API 响应）。"""
    return settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
