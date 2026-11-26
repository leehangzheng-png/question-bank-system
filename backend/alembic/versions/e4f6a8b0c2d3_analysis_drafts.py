"""Add owned AI draft snapshots and atomic application receipts."""
from alembic import op
import sqlalchemy as sa
from app.exceptions import MigrationAuditRequiredError

revision = "e4f6a8b0c2d3"
down_revision = "d3e5f7a9b1c2"
branch_labels = None
depends_on = None


def upgrade():
    from app.services.analysis_schema import require_analysis_unique_constraints
    require_analysis_unique_constraints(op.get_bind(), tags_only=True)
    if "analysis_drafts" in sa.inspect(op.get_bind()).get_table_names():
        raise MigrationAuditRequiredError("Preexisting analysis draft table requires manual audit")
    op.create_table("analysis_drafts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("snapshots", sa.JSON(), nullable=False),
        sa.Column("results", sa.JSON()), sa.Column("receipt", sa.JSON()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("claim_token", sa.String(36)), sa.Column("lease_until", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "request_id", name="uq_analysis_owner_request"))
    op.create_index("ix_analysis_status_lease", "analysis_drafts", ["status", "lease_until"])


def downgrade():
    raise RuntimeError("Downgrading would lose analysis application receipts")
