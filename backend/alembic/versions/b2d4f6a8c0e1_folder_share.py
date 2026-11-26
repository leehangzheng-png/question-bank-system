"""Favorite folder sharing links.

Revision ID: b2d4f6a8c0e1
Revises: f7c1d3e5a9b2

纯新增一张表 favorite_folder_shares（每个夹最多一条、token 唯一），
删夹/删用户级联清理；upgrade 识别"表已存在"整体跳过，downgrade 删表。
"""
from alembic import op
import sqlalchemy as sa

revision = 'b2d4f6a8c0e1'
down_revision = 'f7c1d3e5a9b2'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    tables = _tables()
    if 'favorite_folders' not in tables or 'users' not in tables:
        return
    if 'favorite_folder_shares' in tables:
        return
    op.create_table(
        'favorite_folder_shares',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('user_id', sa.Integer(),
                  sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('folder_id', sa.Integer(),
                  sa.ForeignKey('favorite_folders.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token', sa.String(length=32), nullable=False),
        sa.Column('password_hash', sa.String(length=128), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('view_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('folder_id', name='uq_favorite_folder_share'),
    )
    op.create_index('ix_favorite_folder_share_token', 'favorite_folder_shares', ['token'], unique=True)


def downgrade():
    if 'favorite_folder_shares' in _tables():
        op.drop_index('ix_favorite_folder_share_token', table_name='favorite_folder_shares')
        op.drop_table('favorite_folder_shares')
