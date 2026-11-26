"""Per-row skip codes, byte-identical copies allowed, wider skip_code.

Revision ID: b7d9f1a3c5e7
Revises: a8c0e2f4b6d8

复审落地的三件事都在这一步，且必须对**两种历史形状**都成立：

1. `row_skip_codes`（逐行被挡原因）：P4 整改清单与报告的唯一输入；
2. `(batch_id, sha256)` 唯一键 → 普通索引 `ix_import_batch_item_digest`：
   目录里两份逐字节相同的原件要各占一行（原来创建批次直接 500，复审 I-5）；
   `policy_decision` 的 CHECK 同时接受 `duplicate_bytes`；
3. `skip_code` 宽度 24 → 40：`pair_merge_not_implemented` 有 26 字符，
   SQLite 忽略长度，但本项目按「SQLite 开发 / MySQL 部署」口径验收。

正式库在 02:5x 拿到 `a8c0e2f4b6d8` 的原始形状后，曾被就地重放过一次新版本形状
（当时未对外发布，且台账为空）。所以 `upgrade()` 必须先识别"已经是新形状"并整体跳过，
只让版本号前进。
"""
from alembic import op
import sqlalchemy as sa

revision = 'b7d9f1a3c5e7'
down_revision = 'a8c0e2f4b6d8'
branch_labels = None
depends_on = None

_DECISION_CHECK = ("policy_decision IS NULL OR policy_decision IN "
                   "('include','skip_version','pair_target','skip_container','duplicate_bytes')")


def _shapes(bind):
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if 'import_batch_items' not in tables:
        return None
    columns = {row['name']: row for row in inspector.get_columns('import_batch_items')}
    uniques = {tuple(sorted(row['column_names']))
               for row in inspector.get_unique_constraints('import_batch_items')}
    indexes = {row['name'] for row in inspector.get_indexes('import_batch_items')}
    return columns, uniques, indexes


def upgrade():
    bind = op.get_bind()
    shapes = _shapes(bind)
    if shapes is None:
        return  # 空库由 a8c0e2f4b6d8 负责；这里无事可做，不能凭空造表
    columns, uniques, indexes = shapes
    needs_column = 'row_skip_codes' not in columns
    needs_key_drop = ('batch_id', 'sha256') in uniques
    needs_check = 'duplicate_bytes' not in bind.execute(sa.text(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='import_batch_items'"
    )).scalar()[0]
    skip_type = columns['skip_code']['type']
    needs_width = getattr(skip_type, 'length', None) == 24
    needs_index = 'ix_import_batch_item_digest' not in indexes
    if not (needs_column or needs_key_drop or needs_check or needs_width or needs_index):
        return  # 本机正式库的重放结果就是这一形状

    if needs_key_drop or needs_check or needs_width:
        # 唯一键、CHECK 与列宽都要重建表才能改掉；SQLite 没有 ALTER DROP CONSTRAINT。
        # batch_alter_table 会把数据整表搬过去，因此台账非空时也安全。
        with op.batch_alter_table('import_batch_items', recreate='always') as batch:
            if needs_key_drop:
                batch.drop_constraint('uq_import_batch_item_sha256', type_='unique')
            if needs_check:
                batch.drop_constraint('ck_import_batch_item_decision', type_='check')
                batch.create_check_constraint('ck_import_batch_item_decision', _DECISION_CHECK)
            if needs_width:
                batch.alter_column('skip_code', existing_type=sa.String(24),
                                   type_=sa.String(40), existing_nullable=True)
            if needs_column:
                batch.add_column(sa.Column('row_skip_codes', sa.JSON(), nullable=False,
                                           server_default='{}'))
    elif needs_column:
        op.add_column('import_batch_items',
                      sa.Column('row_skip_codes', sa.JSON(), nullable=False,
                                server_default='{}'))

    if needs_index:
        op.create_index('ix_import_batch_item_digest', 'import_batch_items',
                        ['batch_id', 'sha256'])


def downgrade():
    bind = op.get_bind()
    if _shapes(bind) is None:
        return
    clash = bind.execute(sa.text(
        'SELECT COUNT(*) FROM (SELECT batch_id, sha256 FROM import_batch_items'
        ' GROUP BY batch_id, sha256 HAVING COUNT(*) > 1)')).scalar()
    if clash:
        raise RuntimeError(
            f'Downgrading would break (batch_id, sha256) uniqueness: {clash} 组逐字节副本共存')
    with op.batch_alter_table('import_batch_items', recreate='always') as batch:
        batch.drop_column('row_skip_codes')
        batch.create_unique_constraint('uq_import_batch_item_sha256', ['batch_id', 'sha256'])
    op.drop_index('ix_import_batch_item_digest', table_name='import_batch_items')
