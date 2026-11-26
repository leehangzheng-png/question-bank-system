"""One migrated row serializes queue-capacity admission."""
from sqlalchemy import CheckConstraint, Integer
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class ExportTaskAdmission(Base):
    __tablename__ = 'export_task_admission'
    __table_args__ = (CheckConstraint('id = 1', name='ck_export_admission_singleton'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
