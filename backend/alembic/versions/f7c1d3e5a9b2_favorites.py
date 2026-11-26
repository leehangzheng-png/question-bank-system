"""Favorites: personal folders and items.

Revision ID: f7c1d3e5a9b2
Revises: e6a8b0c2d4f6

纯新增两张表，不重建既有表：favorite_folders（按 user_id 隔离，夹名唯一）与
favorite_items（夹内题目唯一）。删夹/删题都由外键级联清理；upgrade 识别"表已存在"
整体跳过，downgrade 删表（收藏是可重新积累的个人数据）。
"""
from alembic import op
import sqlalchemy as sa

revision = 'f7c1d3e5a9b2'
down_revision = 'e6a8b0c2d4f6'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    tables = _tables()
    if 'questions' not in tables or 'users' not in tables:
        return
    if 'favorite_folders' in tables and 'favorite_items' in tables:
        return
    if 'favorite_folders' not in tables:
        op.create_table(
            'favorite_folders',
            sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column('user_id', sa.Integer(),
                      sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('name', sa.String(length=50), nullable=False),
            sa.Column('note', sa.Text(), nullable=True),
            sa.Column('sort', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('user_id', 'name', name='uq_favorite_folder_name'),
        )
        op.create_index('ix_favorite_folder_user', 'favorite_folders', ['user_id'])
        op.create_index('ix_favorite_folder_user_sort', 'favorite_folders', ['user_id', 'sort'])
    if 'favorite_items' not in tables:
        op.create_table(
            'favorite_items',
            sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column('folder_id', sa.Integer(),
                      sa.ForeignKey('favorite_folders.id', ondelete='CASCADE'), nullable=False),
            sa.Column('question_id', sa.Integer(),
                      sa.ForeignKey('questions.id', ondelete='CASCADE'), nullable=False),
            sa.Column('note', sa.Text(), nullable=True),
            sa.Column('sort', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('folder_id', 'question_id', name='uq_favorite_item'),
        )
        op.create_index('ix_favorite_item_folder_sort', 'favorite_items', ['folder_id', 'sort'])
        op.create_index('ix_favorite_item_question', 'favorite_items', ['question_id'])


def downgrade():
    tables = _tables()
    if 'favorite_items' in tables:
        op.drop_index('ix_favorite_item_question', table_name='favorite_items')
        op.drop_index('ix_favorite_item_folder_sort', table_name='favorite_items')
        op.drop_table('favorite_items')
    if 'favorite_folders' in tables:
        op.drop_index('ix_favorite_folder_user_sort', table_name='favorite_folders')
        op.drop_index('ix_favorite_folder_user', table_name='favorite_folders')
        op.drop_table('favorite_folders')
