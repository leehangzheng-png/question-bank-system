"""备份记录 ORM 模型。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Integer, String, DateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Backup(Base):
    """备份记录表。

    记录数据库自动备份的元信息。

    Attributes:
        id: 主键。
        path: 备份文件路径。
        size_kb: 文件大小 (KB)。
        note: 备份备注。
        created_at: 备份时间。
    """

    __tablename__ = "backups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    size_kb: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    note: Mapped[str | None] = mapped_column(String(500), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    def __repr__(self) -> str:
        return f"<Backup(id={self.id}, path='{self.path}', size={self.size_kb}KB)>"
