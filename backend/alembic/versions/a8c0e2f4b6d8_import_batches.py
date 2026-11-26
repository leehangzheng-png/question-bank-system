"""Add the durable batch-import ledger (batches + per-file items).

Revision ID: a8c0e2f4b6d8
Revises: e4f6a8b0c2d3

形状**冻结**：本 revision 在 2026-11-11 02:5x 已应用到本机正式库，因此此后不得就地修订
（复审 N-5）。逐行原因码列、`(batch_id, sha256)` 唯一键降级与 `skip_code` 加宽
都在 `b7d9f1a3c5e7_ledger_row_codes` 里做。
"""
from alembic import op
import sqlalchemy as sa

revision = 'a8c0e2f4b6d8'
down_revision = 'e4f6a8b0c2d3'
branch_labels = None
depends_on = None


def upgrade():
    # 测试与本机初始化都可能已经用 Base.metadata.create_all 建过表，
    # 迁移必须可重复执行，不能因为表或索引已存在就失败。
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if 'import_batches' not in existing:
        op.create_table(
            'import_batches',
            sa.Column('id', sa.String(32), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('username', sa.String(50), nullable=False),
            sa.Column('request_id', sa.String(32), nullable=False),
            sa.Column('request_fingerprint', sa.String(64), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('corpus_root', sa.String(500), nullable=False),
            sa.Column('source_version_policy', sa.String(16), nullable=False),
            sa.Column('dedup_scope', sa.String(8), nullable=False),
            sa.Column('duplicate_policy', sa.String(8), nullable=False),
            sa.Column('subject_id', sa.Integer(), nullable=False),
            sa.Column('tag_ids', sa.JSON(), nullable=False),
            sa.Column('total_items', sa.Integer(), nullable=False),
            sa.Column('succeeded_items', sa.Integer(), nullable=False),
            sa.Column('skipped_items', sa.Integer(), nullable=False),
            sa.Column('failed_items', sa.Integer(), nullable=False),
            sa.Column('questions_expected', sa.Integer(), nullable=False),
            sa.Column('questions_imported', sa.Integer(), nullable=False),
            sa.Column('questions_skipped', sa.Integer(), nullable=False),
            sa.Column('budget_snapshot', sa.JSON(), nullable=False),
            sa.Column('runtime_generation', sa.String(32), nullable=False),
            sa.Column('claim_token', sa.String(32), nullable=True),
            sa.Column('lease_until', sa.DateTime(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('started_at', sa.DateTime(), nullable=True),
            sa.Column('finished_at', sa.DateTime(), nullable=True),
            sa.Column('error_code', sa.String(40), nullable=True),
            sa.Column('auto_review', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.UniqueConstraint('user_id', 'request_id', name='uq_import_batch_user_request'),
            sa.CheckConstraint(
                "status IN ('queued','running','cancelling','completed','failed','cancelled')",
                name='ck_import_batch_status'),
            sa.CheckConstraint(
                "source_version_policy IN ('analysis_only','paper_only','pair_merge')",
                name='ck_import_batch_policy'),
            sa.CheckConstraint(
                'total_items >= 0 AND succeeded_items >= 0 AND skipped_items >= 0 '
                'AND failed_items >= 0 AND succeeded_items + skipped_items + failed_items '
                '<= total_items', name='ck_import_batch_counts'),
        )
        op.create_index('ix_import_batch_queue', 'import_batches', ['status', 'created_at', 'id'])
        op.create_index('ix_import_batch_owner', 'import_batches', ['user_id', 'created_at', 'id'])

    if 'import_batch_items' not in existing:
        op.create_table(
            'import_batch_items',
            sa.Column('batch_id', sa.String(32),
                      sa.ForeignKey('import_batches.id', ondelete='CASCADE'), primary_key=True),
            sa.Column('ordinal', sa.Integer(), primary_key=True),
            sa.Column('rel_path', sa.String(500), nullable=False),
            sa.Column('abs_path', sa.String(500), nullable=False),
            sa.Column('sha256', sa.String(64), nullable=False),
            sa.Column('size_bytes', sa.BigInteger(), nullable=False),
            sa.Column('container', sa.String(8), nullable=False),
            sa.Column('status', sa.String(12), nullable=False),
            sa.Column('skip_reason', sa.String(255), nullable=True),
            sa.Column('skip_code', sa.String(24), nullable=True),
            sa.Column('policy_decision', sa.String(16), nullable=True),
            sa.Column('paired_with', sa.String(500), nullable=True),
            sa.Column('preview_questions', sa.Integer(), nullable=False),
            sa.Column('imported_questions', sa.Integer(), nullable=False),
            sa.Column('skipped_questions', sa.Integer(), nullable=False),
            sa.Column('unknown_answer_rows', sa.Integer(), nullable=False),
            sa.Column('blocked_rows', sa.Integer(), nullable=False),
            sa.Column('numbering_markers', sa.Integer(), nullable=False),
            sa.Column('split_blocks', sa.Integer(), nullable=False),
            sa.Column('elapsed_sec', sa.Float(), nullable=False),
            sa.Column('session_id', sa.String(32), nullable=True),
            sa.Column('import_record_id', sa.Integer(), nullable=True),
            sa.Column('backup_id', sa.String(32), nullable=True),
            sa.Column('error_code', sa.String(24), nullable=True),
            sa.Column('error_message', sa.String(255), nullable=True),
            sa.UniqueConstraint('batch_id', 'ordinal', name='uq_import_batch_item_ordinal'),
            sa.UniqueConstraint('batch_id', 'sha256', name='uq_import_batch_item_sha256'),
            sa.CheckConstraint(
                "status IN ('pending','running','imported','skipped','failed')",
                name='ck_import_batch_item_status'),
            sa.CheckConstraint(
                "policy_decision IS NULL OR policy_decision IN "
                "('include','skip_version','pair_target','skip_container')",
                name='ck_import_batch_item_decision'),
            sa.CheckConstraint('ordinal > 0', name='ck_import_batch_item_ordinal_positive'),
        )
        op.create_index('ix_import_batch_item_queue', 'import_batch_items',
                        ['batch_id', 'status', 'ordinal'])
        op.create_index('ix_import_batch_item_sha', 'import_batch_items', ['sha256', 'status'])


def downgrade():
    # 台账只有在"已经有内容"时才不可丢弃；空表允许降级，
    # 否则任何 schema 级降级演练（迁移测试、离线副本预演）都会被这一步卡住。
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table in ('import_batch_items', 'import_batches'):
        if table in tables and bind.execute(sa.text(f'SELECT COUNT(*) FROM {table}')).scalar():
            raise RuntimeError(
                f'Downgrading would discard the batch-import ledger ({table} 非空)')
    for table in ('import_batch_items', 'import_batches'):
        if table in inspector.get_table_names():
            for index in sa.inspect(bind).get_indexes(table):
                op.drop_index(index['name'], table_name=table)
            op.drop_table(table)
