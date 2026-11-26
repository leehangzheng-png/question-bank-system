"""Persist smart-text previews and make each confirmation unique.

Revision ID: e5f7a9b1c3d5
Revises: d4e6f8a0b2c4
"""

from alembic import op
import sqlalchemy as sa


revision = "e5f7a9b1c3d5"
down_revision = "d4e6f8a0b2c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"]: column for column in inspector.get_columns("imports")}
    if "smart_text_draft_id" not in columns:
        op.add_column("imports", sa.Column("smart_text_draft_id", sa.String(32), nullable=True))
    elif (not columns["smart_text_draft_id"]["nullable"]
          or columns["smart_text_draft_id"]["type"].length != 32):
        raise RuntimeError("Existing imports.smart_text_draft_id requires manual schema audit")
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"]: index for index in inspector.get_indexes("imports")}
    if "uq_imports_smart_text_draft_id" not in indexes:
        op.create_index(
            "uq_imports_smart_text_draft_id", "imports", ["smart_text_draft_id"], unique=True,
        )
    elif (indexes["uq_imports_smart_text_draft_id"]["column_names"] != ["smart_text_draft_id"]
          or not indexes["uq_imports_smart_text_draft_id"]["unique"]):
        raise RuntimeError("Existing smart-text import index requires manual schema audit")

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("smart_text_drafts"):
        op.create_table(
            "smart_text_drafts",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("questions", sa.JSON(), nullable=False),
            sa.Column("confirmation_digest", sa.String(64), nullable=True),
            sa.Column("claim_id", sa.String(32), nullable=True),
            sa.Column("lease_until", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
        )
    else:
        required = {
            "id", "user_id", "version", "status", "questions", "confirmation_digest",
            "claim_id", "lease_until",
            "created_at", "expires_at",
        }
        if not required <= {column["name"] for column in inspector.get_columns("smart_text_drafts")}:
            raise RuntimeError("Existing smart_text_drafts table requires manual schema audit")
    inspector = sa.inspect(op.get_bind())
    draft_indexes = {index["name"]: index for index in inspector.get_indexes("smart_text_drafts")}
    if "ix_smart_text_drafts_owner_expiry" not in draft_indexes:
        op.create_index(
            "ix_smart_text_drafts_owner_expiry", "smart_text_drafts", ["user_id", "expires_at"],
        )
    elif draft_indexes["ix_smart_text_drafts_owner_expiry"]["column_names"] != ["user_id", "expires_at"]:
        raise RuntimeError("Existing smart-text expiry index requires manual schema audit")


def downgrade() -> None:
    raise RuntimeError("Downgrading would lose smart-text draft state")
