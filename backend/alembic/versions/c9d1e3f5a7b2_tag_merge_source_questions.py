"""Tag merge log: keep the full source question set.

Revision ID: c9d1e3f5a7b2
Revises: c7e9b1d3f5a7

撤销需要「合并前 source 标签上的全部题号」，而 question_ids 只存了实际搬走的差集：
与 target 重叠、无需搬动的题不在其中，只按差集撤销会让这些题永久丢掉 source 侧标签。
这里补一列 source_question_ids。

幂等：表不存在（早期空库）或列已存在（本机正式库已升过）时整体跳过。
历史行保持 server_default '[]'；undo 在没有该列数据时退回按 question_ids 恢复，
即旧行为——它恢复不了的交集题不能凭空补出来，只能承认历史台账不可补全。
"""
from alembic import op
import sqlalchemy as sa

revision = 'c9d1e3f5a7b2'
down_revision = 'c7e9b1d3f5a7'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table_name: str):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}


def upgrade():
    if 'tag_merge_logs' not in _tables():
        return
    if 'source_question_ids' not in _columns('tag_merge_logs'):
        op.add_column(
            'tag_merge_logs',
            sa.Column('source_question_ids', sa.Text(), nullable=False, server_default='[]'),
        )
    # 老行未必被 server_default 填好：显式归一成 '[]'，undo 的 json.loads 就永远有可解析的值。
    op.execute(
        "UPDATE tag_merge_logs SET source_question_ids = '[]' "
        "WHERE source_question_ids IS NULL OR source_question_ids = ''"
    )


def downgrade():
    if 'tag_merge_logs' in _tables() and 'source_question_ids' in _columns('tag_merge_logs'):
        with op.batch_alter_table('tag_merge_logs') as batch:
            batch.drop_column('source_question_ids')