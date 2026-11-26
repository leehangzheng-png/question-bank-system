"""收藏夹与收藏题目（个人数据，按 user_id 隔离）。

- 收藏夹可备注、可排序；夹内题目可备注、可排序（sort 小的在前）。
- 删夹级联删收藏项；删题由 questions 外键级联删收藏项，删除服务里另有显式清理。
- 默认收藏夹按需惰性创建（ensure_default_folder），用户不必先建夹。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class FavoriteFolder(Base):
    __tablename__ = 'favorite_folders'
    __table_args__ = (
        UniqueConstraint('user_id', 'name', name='uq_favorite_folder_name'),
        # 索引名与迁移 f7c1d3e5a9b2 完全一致（空库迁移测试会比对 metadata 索引集合）
        Index('ix_favorite_folder_user', 'user_id'),
        Index('ix_favorite_folder_user_sort', 'user_id', 'sort'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    def __repr__(self) -> str:
        return f"<FavoriteFolder(id={self.id}, user_id={self.user_id}, name='{self.name}')>"


class FavoriteItem(Base):
    __tablename__ = 'favorite_items'
    __table_args__ = (
        UniqueConstraint('folder_id', 'question_id', name='uq_favorite_item'),
        Index('ix_favorite_item_folder_sort', 'folder_id', 'sort'),
        Index('ix_favorite_item_question', 'question_id'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    folder_id: Mapped[int] = mapped_column(
        Integer, ForeignKey('favorite_folders.id', ondelete='CASCADE'), nullable=False)
    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey('questions.id', ondelete='CASCADE'), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    def __repr__(self) -> str:
        return f"<FavoriteItem(id={self.id}, folder_id={self.folder_id}, question_id={self.question_id})>"

class FavoriteFolderShare(Base):
    """收藏夹公开分享：一个夹最多一条链接，可设密码与过期时间。"""

    __tablename__ = 'favorite_folder_shares'
    __table_args__ = (
        UniqueConstraint('folder_id', name='uq_favorite_folder_share'),
        Index('ix_favorite_folder_share_token', 'token', unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    folder_id: Mapped[int] = mapped_column(
        Integer, ForeignKey('favorite_folders.id', ondelete='CASCADE'), nullable=False)
    token: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    view_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    @staticmethod
    def generate_token() -> str:
        import secrets
        return secrets.token_urlsafe(12)

    def __repr__(self) -> str:
        return f"<FavoriteFolderShare(id={self.id}, folder_id={self.folder_id})>"
