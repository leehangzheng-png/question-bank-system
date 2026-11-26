"""Retain the original document filename and actual import format.

Revision ID: f6a8c0d2e4b6
Revises: e5f7a9b1c3d5
"""

from alembic import op
import sqlalchemy as sa


revision = "f6a8c0d2e4b6"
down_revision = "e5f7a9b1c3d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"]: column for column in sa.inspect(op.get_bind()).get_columns("smart_doc_sessions")}
    for name, length in (("source_filename", 255), ("source_format", 20)):
        if name not in columns:
            op.add_column("smart_doc_sessions", sa.Column(name, sa.String(length), nullable=True))
        elif (not columns[name]["nullable"] or columns[name]["type"].length != length):
            raise RuntimeError(f"Existing smart_doc_sessions.{name} requires manual schema audit")


def downgrade() -> None:
    raise RuntimeError("Downgrading would lose smart-document source metadata")
