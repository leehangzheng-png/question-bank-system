"""add share_links.user_id

Revision ID: a1f2c3d4e5b6
Revises: 74fa8c30ab58
Create Date: 2026-09-05
"""
from typing import Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1f2c3d4e5b6'
down_revision: Union[str, None] = '74fa8c30ab58'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('share_links') as batch_op:
        batch_op.add_column(
            sa.Column('user_id', sa.Integer(), nullable=True, comment='创建者用户 ID，历史数据为 NULL')
        )
        batch_op.create_foreign_key(
            'fk_share_links_user_id_users',
            'users',
            ['user_id'],
            ['user_id'],
            ondelete='SET NULL',
        )
        batch_op.create_index('ix_share_links_user_id', ['user_id'])


def downgrade() -> None:
    with op.batch_alter_table('share_links') as batch_op:
        batch_op.drop_index('ix_share_links_user_id')
        batch_op.drop_constraint('fk_share_links_user_id_users', type_='foreignkey')
        batch_op.drop_column('user_id')
