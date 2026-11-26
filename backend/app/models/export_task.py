"""Durable ordinary-export state; output files remain private and disposable."""
from datetime import datetime, timezone
from typing import Any
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class ExportTask(Base):
    __tablename__ = 'export_tasks'
    __table_args__ = (
        UniqueConstraint('user_id', 'request_id', name='uq_export_task_user_request'),
        CheckConstraint("status IN ('queued','running','cancelling','succeeded','failed','cancelled','timed_out','expired')", name='ck_export_task_status'),
        CheckConstraint('total_count > 0 AND processed_count >= 0 AND processed_count <= total_count', name='ck_export_task_counts'),
        Index('ix_export_task_queue', 'status', 'created_at', 'id'),
        Index('ix_export_task_owner', 'user_id', 'created_at', 'id'),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    request_id: Mapped[str] = mapped_column(String(32), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default='question_export')
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='queued')
    format: Mapped[str] = mapped_column(String(8), nullable=False)
    watermark: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    question_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False)
    processed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase: Mapped[str] = mapped_column(String(20), nullable=False, default='queued')
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    runtime_generation: Mapped[str] = mapped_column(String(32), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    result_relative_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    result_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    result_content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    result_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    result_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
