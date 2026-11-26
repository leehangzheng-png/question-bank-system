"""Durable upload ownership, draft protection and reclamation tombstones."""
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Integer, String, CheckConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class ImageDraft(Base):
    __tablename__ = 'image_drafts'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    # Intentionally not a FK: deleting a question must preserve cancelled draft history.
    question_id: Mapped[int | None] = mapped_column(Integer)
    base_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    base_revision: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    __table_args__ = (CheckConstraint("status IN ('active','saved','cancelled')", name='ck_image_draft_status'),)


class ImageAsset(Base):
    __tablename__ = 'image_assets'
    path: Mapped[str] = mapped_column(String(512), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey('users.id'))
    draft_id: Mapped[str | None] = mapped_column(ForeignKey('image_drafts.id'))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    lease_until: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(255))
    __table_args__ = (CheckConstraint("status IN ('writing','ready','deleting','deleted')", name='ck_image_asset_status'),
                     Index('ix_image_asset_reap', 'status', 'lease_until'))


class ImageAssetLock(Base):
    __tablename__ = 'image_asset_lock'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    __table_args__ = (CheckConstraint('id = 1', name='ck_image_asset_lock_singleton'),)
