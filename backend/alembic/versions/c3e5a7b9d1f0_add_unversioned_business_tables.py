"""Create business tables previously supplied only by create_all.

Revision ID: c3e5a7b9d1f0
Revises: b2d4f6a8c0e2
"""

from alembic import op
import sqlalchemy as sa


revision = "c3e5a7b9d1f0"
down_revision = "b2d4f6a8c0e2"
branch_labels = None
depends_on = None


def _existing_table_is_compatible(
    inspector,
    table_name: str,
    required: set[str],
    nullable: set[str],
    foreign_keys: set[tuple[str, str, str, str | None]],
    indexes: set[str] = frozenset(),
) -> bool:
    if not inspector.has_table(table_name):
        return False
    columns = {column["name"]: column for column in inspector.get_columns(table_name)}
    actual_fks = {
        (
            fk["constrained_columns"][0],
            fk["referred_table"],
            fk["referred_columns"][0],
            (fk.get("options") or {}).get("ondelete"),
        )
        for fk in inspector.get_foreign_keys(table_name)
    }
    actual_indexes = {index["name"] for index in inspector.get_indexes(table_name)}
    if (
        not required <= columns.keys()
        or inspector.get_pk_constraint(table_name).get("constrained_columns") != ["id"]
        or any(
            columns[name]["nullable"] != (name in nullable)
            for name in required - {"id"}
        )
        or actual_fks != foreign_keys
        or not indexes <= actual_indexes
    ):
        raise RuntimeError(f"Existing {table_name} table requires manual schema audit")
    return True


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("users") or not inspector.has_table("questions"):
        raise RuntimeError("Business tables require versioned users and questions")

    if not _existing_table_is_compatible(
        inspector, "papers",
        {"id", "user_id", "title", "description", "question_ids_order", "total_score",
         "time_limit_minutes", "created_at", "updated_at"},
        {"description", "time_limit_minutes"},
        {("user_id", "users", "id", "CASCADE")},
    ):
        op.create_table(
            "papers",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("description", sa.Text()),
            sa.Column("question_ids_order", sa.JSON(), nullable=False),
            sa.Column("total_score", sa.Float(), nullable=False),
            sa.Column("time_limit_minutes", sa.SmallInteger()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )

    if not _existing_table_is_compatible(
        inspector, "practice_sessions",
        {"id", "user_id", "mode", "filters", "total_questions", "answered_count",
         "correct_count", "is_completed", "started_at", "completed_at"},
        {"filters", "completed_at"},
        {("user_id", "users", "id", None)},
        {"ix_practice_sessions_user_id"},
    ):
        op.create_table(
            "practice_sessions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("mode", sa.String(20), nullable=False),
            sa.Column("filters", sa.JSON()),
            sa.Column("total_questions", sa.Integer(), nullable=False),
            sa.Column("answered_count", sa.Integer(), nullable=False),
            sa.Column("correct_count", sa.Integer(), nullable=False),
            sa.Column("is_completed", sa.Boolean(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("completed_at", sa.DateTime()),
        )
        op.create_index("ix_practice_sessions_user_id", "practice_sessions", ["user_id"])

    if not _existing_table_is_compatible(
        inspector, "practice_answers",
        {"id", "session_id", "question_id", "user_answer", "is_correct",
         "time_spent_ms", "answered_at"},
        {"user_answer"},
        {("session_id", "practice_sessions", "id", None),
         ("question_id", "questions", "id", None)},
        {"ix_practice_answers_session_id"},
    ):
        op.create_table(
            "practice_answers",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("session_id", sa.Integer(), sa.ForeignKey("practice_sessions.id"), nullable=False),
            sa.Column("question_id", sa.Integer(), sa.ForeignKey("questions.id"), nullable=False),
            sa.Column("user_answer", sa.Text()),
            sa.Column("is_correct", sa.Boolean(), nullable=False),
            sa.Column("time_spent_ms", sa.Integer(), nullable=False),
            sa.Column("answered_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_practice_answers_session_id", "practice_answers", ["session_id"])


def downgrade() -> None:
    raise RuntimeError("Downgrading would risk deleting unversioned business data")
