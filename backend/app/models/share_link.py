"""分享链接 ORM 模型 — 支持密码保护和过期时间。"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ShareLink(Base):
    """题目分享链接表。

    生成 token 后可通过公开 URL 访问题目，无需登录。
    可选：密码保护、过期时间。
    """

    __tablename__ = "share_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="创建者用户 ID，历史数据为 NULL",
    )
    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("questions.id", ondelete="CASCADE"), nullable=False
    )
    token: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True
    )
    password_hash: Mapped[str | None] = mapped_column(
        String(128), default=None, comment="bcrypt hash，NULL 表示无密码"
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime, default=None, comment="过期时间，NULL 表示永不过期"
    )
    view_count: Mapped[int] = mapped_column(
        Integer, default=0, comment="查看次数"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )

    @staticmethod
    def generate_token() -> str:
        """生成 16 位随机 token。"""
        return secrets.token_urlsafe(12)
