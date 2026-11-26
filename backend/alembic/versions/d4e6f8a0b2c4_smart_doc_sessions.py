"""Persist smart-document previews and enforce one import per session.

Revision ID: d4e6f8a0b2c4
Revises: c3e5a7b9d1f0
"""

from alembic import op
import sqlalchemy as sa


revision = "d4e6f8a0b2c4"
down_revision = "c3e5a7b9d1f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"]: column for column in inspector.get_columns("imports")}
    if "smart_doc_session_id" not in columns:
        op.add_column("imports", sa.Column("smart_doc_session_id", sa.String(32), nullable=True))
    elif (not columns["smart_doc_session_id"]["nullable"]
          or columns["smart_doc_session_id"]["type"].length != 32):
        raise RuntimeError("Existing imports.smart_doc_session_id requires manual schema audit")
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"]: index for index in inspector.get_indexes("imports")}
    if "uq_imports_smart_doc_session_id" not in indexes:
        op.create_index(
            "uq_imports_smart_doc_session_id", "imports", ["smart_doc_session_id"], unique=True,
        )
    elif (indexes["uq_imports_smart_doc_session_id"]["column_names"] != ["smart_doc_session_id"]
          or not indexes["uq_imports_smart_doc_session_id"]["unique"]):
        raise RuntimeError("Existing smart-doc import index requires manual schema audit")

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("smart_doc_sessions"):
        op.create_table(
        "smart_doc_sessions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("questions", sa.JSON(), nullable=False),
        sa.Column("image_urls", sa.JSON(), nullable=False),
        sa.Column("image_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.Column("claim_id", sa.String(32), nullable=True),
        sa.Column("selected_indices", sa.JSON(), nullable=True),
        sa.Column("subject_id", sa.Integer(), nullable=True),
        sa.Column("tag_ids", sa.JSON(), nullable=True),
        )
    else:
        required = {
            "id", "user_id", "status", "questions", "image_urls", "image_count",
            "created_at", "expires_at", "lease_until", "claim_id", "selected_indices",
            "subject_id", "tag_ids",
        }
        if not required <= {column["name"] for column in inspector.get_columns("smart_doc_sessions")}:
            raise RuntimeError("Existing smart_doc_sessions table requires manual schema audit")
    inspector = sa.inspect(op.get_bind())
    session_indexes = {index["name"]: index for index in inspector.get_indexes("smart_doc_sessions")}
    if "ix_smart_doc_sessions_owner_expiry" not in session_indexes:
        op.create_index(
            "ix_smart_doc_sessions_owner_expiry", "smart_doc_sessions", ["user_id", "expires_at"],
        )
    elif (session_indexes["ix_smart_doc_sessions_owner_expiry"]["column_names"]
          != ["user_id", "expires_at"]):
        raise RuntimeError("Existing smart-doc expiry index requires manual schema audit")


def downgrade() -> None:
    raise RuntimeError("Downgrading would lose document-import session state")
