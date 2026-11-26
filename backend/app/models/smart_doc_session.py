"""持久化的文档智能导入预览与确认状态。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SmartDocSession(Base):
    __tablename__ = "smart_doc_sessions"
    __table_args__ = (Index("ix_smart_doc_sessions_owner_expiry", "user_id", "expires_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    questions: Mapped[list] = mapped_column(JSON, nullable=False)
    image_urls: Mapped[list] = mapped_column(JSON, nullable=False)
    image_count: Mapped[int] = mapped_column(Integer, nullable=False)
    source_filename: Mapped[str | None] = mapped_column(String(255))
    source_format: Mapped[str | None] = mapped_column(String(20))
    source_digest: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    claim_id: Mapped[str | None] = mapped_column(String(32))
    selected_indices: Mapped[list | None] = mapped_column(JSON)
    subject_id: Mapped[int | None] = mapped_column(Integer)
    tag_ids: Mapped[list | None] = mapped_column(JSON)
    review_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    review_state: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
