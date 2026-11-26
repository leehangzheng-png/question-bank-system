"""Repair the historical share_links.user_id foreign-key target.

Revision ID: b2d4f6a8c0e2
Revises: a1f2c3d4e5b6
"""

from alembic import op
from sqlalchemy import inspect


revision = "b2d4f6a8c0e2"
down_revision = "a1f2c3d4e5b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if not inspector.has_table("users") or not inspector.has_table("share_links"):
        raise RuntimeError("Share owner FK repair requires users and share_links")
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    share_columns = {column["name"] for column in inspector.get_columns("share_links")}
    if "id" not in user_columns or "user_id" not in share_columns:
        raise RuntimeError("Share owner FK repair found an unexpected schema")

    owner_fks = [
        fk for fk in inspector.get_foreign_keys("share_links")
        if fk["constrained_columns"] == ["user_id"]
    ]
    if len(owner_fks) > 1:
        raise RuntimeError("Share owner has multiple foreign keys")
    old_fk = owner_fks[0] if owner_fks else None
    if old_fk and (
        old_fk["referred_table"] == "users"
        and old_fk["referred_columns"] == ["id"]
        and old_fk.get("options", {}).get("ondelete", "").upper() == "SET NULL"
    ):
        return
    if old_fk and not old_fk["name"]:
        raise RuntimeError("Unnamed share owner FK requires manual migration")

    with op.batch_alter_table("share_links") as batch:
        if old_fk:
            batch.drop_constraint(old_fk["name"], type_="foreignkey")
        batch.create_foreign_key(
            "fk_share_links_user_id_users",
            "users",
            ["user_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    raise RuntimeError("Downgrading would recreate an invalid share owner foreign key")
