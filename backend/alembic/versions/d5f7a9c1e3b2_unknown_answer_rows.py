"""Answer-unknown rows may be imported as 待补 questions (opt-in per batch).

Revision ID: d5f7a9c1e3b2
Revises: c4e6a8b0d2f4

P4 第二轮（用户决定 1B）：同步讲义族把答案写在 `【解答】/【详解】` 里，产品记成解析，
`answer` 为空；P3 的行级闸门因此把整族挡在库外（1100 余题）。决定是"先把题收进来、
答案留待补"，所以给批次加一个显式开关：`import_unknown_answers=True` 时只放行
"答案未知"这一类行（落 answer_status=unknown），缺选项与需人工核验的行照旧挡住。

默认 False = P3 语义不变。纯新增列、带 server_default，不需要重建表；
upgrade 识别"已是新形状"整体跳过，downgrade 在已有批次用着这个开关时拒绝
（否则那些待补题会变成"当年为什么入库"无法复核的历史）。
"""
from alembic import op
import sqlalchemy as sa

revision = 'd5f7a9c1e3b2'
down_revision = 'c4e6a8b0d2f4'
branch_labels = None
depends_on = None


def _columns(table: str):
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return None
    return {row['name'] for row in inspector.get_columns(table)}


def upgrade():
    columns = _columns('import_batches')
    if columns is None:
        return  # 空库由更早的 revision 建表
    if 'import_unknown_answers' not in columns:
        op.add_column('import_batches', sa.Column(
            'import_unknown_answers', sa.Boolean(), nullable=False, server_default='0'))


def downgrade():
    bind = op.get_bind()
    columns = _columns('import_batches')
    if columns is None or 'import_unknown_answers' not in columns:
        return
    opted = bind.execute(sa.text(
        'SELECT COUNT(*) FROM import_batches WHERE import_unknown_answers = 1'
    )).scalar() or 0
    if opted:
        raise RuntimeError(
            f'{opted} 个批次用「答案未知的行也入库」跑过，不能降级：'
            '删掉这一列会让那些待补题失去"为什么入库"的可复核依据')
    op.drop_column('import_batches', 'import_unknown_answers')
