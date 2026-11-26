"""Per-item subject routing for the batch ledger: subject_map + items.subject_id.

Revision ID: c4e6a8b0d2f4
Revises: b7d9f1a3c5e7

「数学 → 年级 → 教材章」这棵树要用起来，批次必须能把不同文件路由到不同叶子：
此前一个批次只有一个 subject_id，569 份语料要么全进一个节点，要么切成 32 个批次
（32 份台账、32 个备份点、32 次维护窗口）。这两列把路由变成批次的一个参数，并把
**结果逐件落台账**——续跑与报告都能复现「这份文件当初进了哪个科目」，而不是只能
相信映射表今天还长什么样。

两列都是纯新增（一个带 server_default、一个可空），不需要重建表。upgrade 必须先
识别「已经是新形状」并整体跳过，只让版本号前进；downgrade 在路由事实已经落下时拒绝，
不静默删掉 provenance。
"""
from alembic import op
import sqlalchemy as sa

revision = 'c4e6a8b0d2f4'
down_revision = 'b7d9f1a3c5e7'
branch_labels = None
depends_on = None


def _columns(table: str):
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return None
    return {row['name'] for row in inspector.get_columns(table)}


def upgrade():
    batch_columns = _columns('import_batches')
    if batch_columns is None:
        return  # 空库由更早的 revision 建表，这里不能凭空造表
    if 'subject_map' not in batch_columns:
        op.add_column('import_batches', sa.Column('subject_map', sa.JSON(),
                      nullable=False, server_default='{}'))
    item_columns = _columns('import_batch_items')
    if item_columns is not None and 'subject_id' not in item_columns:
        op.add_column('import_batch_items', sa.Column('subject_id', sa.Integer(),
                      nullable=True))


def downgrade():
    bind = op.get_bind()
    if _columns('import_batches') is None:
        return
    routed = bind.execute(sa.text(
        'SELECT COUNT(*) FROM import_batch_items WHERE subject_id IS NOT NULL'
    )).scalar() or 0
    mapped = bind.execute(sa.text(
        "SELECT COUNT(*) FROM import_batches WHERE replace(replace(subject_map,' ',''),'null','') NOT IN ('','{}')"
    )).scalar() or 0
    if routed or mapped:
        raise RuntimeError(
            f'路由事实已经落台账，不能降级：{routed} 件带 subject_id、{mapped} 个批次带 subject_map；',
            '删掉这两列会让「这份文件进了哪个科目」变成无法复核的历史')
    item_columns = _columns('import_batch_items')
    if item_columns is not None and 'subject_id' in item_columns:
        op.drop_column('import_batch_items', 'subject_id')
    if 'subject_map' in (_columns('import_batches') or set()):
        op.drop_column('import_batches', 'subject_map')
