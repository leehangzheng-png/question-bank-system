"""Tag merge log.

Revision ID: c7e9b1d3f5a7
Revises: b2d4f6a8c0e1

纯新增一张表 tag_merge_logs（合并台账：source/target 名称与 id、搬走的题号、撤销时间）。
upgrade 识别「表已存在」整体跳过；downgrade 删表。旧库升级时不需要回填。
"""
from alembic import op
import sqlalchemy as sa

revision = 'c7e9b1d3f5a7'
down_revision = 'b2d4f6a8c0e1'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    if 'tags' not in _tables():
        return
    if 'tag_merge_logs' in _tables():
        return
    op.create_table(
        'tag_merge_logs',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('source_tag_id', sa.Integer(), nullable=False),
        sa.Column('source_name', sa.String(length=50), nullable=False),
        sa.Column('target_tag_id', sa.Integer(), nullable=False),
        sa.Column('target_name', sa.String(length=50), nullable=False),
        sa.Column('question_ids', sa.Text(), nullable=False, server_default='[]'),
        sa.Column('moved_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('actor_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('undone_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_tag_merge_logs_created_at', 'tag_merge_logs', ['created_at'])


def downgrade():
    if 'tag_merge_logs' in _tables():
        op.drop_index('ix_tag_merge_logs_created_at', table_name='tag_merge_logs')
        op.drop_table('tag_merge_logs')
