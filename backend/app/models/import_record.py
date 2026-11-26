"""导入记录 ORM 模型。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Integer, String, DateTime, Index, JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ImportRecord(Base):
    """导入记录表。

    记录每次批量导入题目的元信息。

    Attributes:
        id: 主键。
        filename: 导入文件名。
        format: 导入格式 (csv/excel/json/doc)。
        total_count: 总题目数。
        success_count: 成功导入数。
        fail_count: 失败数。
        backup_path: 导入前备份路径。
        created_at: 导入时间。
    """

    __tablename__ = "imports"
    __table_args__ = (
        Index("uq_imports_smart_doc_session_id", "smart_doc_session_id", unique=True),
        Index("uq_imports_smart_text_draft_id", "smart_text_draft_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    smart_doc_session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    smart_text_draft_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    format: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="csv/excel/json/doc"
    )
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    backup_path: Mapped[str | None] = mapped_column(String(500), default=None)
    # Audit snapshots deliberately survive deletion of the user or backup row.
    owner_id: Mapped[int | None] = mapped_column(Integer)
    source_digest: Mapped[str | None] = mapped_column(String(64))
    source_kind: Mapped[str | None] = mapped_column(String(20))
    backup_id: Mapped[int | None] = mapped_column(Integer)
    duplicates_skipped: Mapped[int | None] = mapped_column(Integer)
    errors: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    def __repr__(self) -> str:
        return (
            f"<ImportRecord(id={self.id}, file='{self.filename}', "
            f"total={self.total_count}, ok={self.success_count}, fail={self.fail_count})>"
        )
