"""Add durable ordinary-export tasks and a queue admission lock.

Revision ID: a7b9c1d3e5f7
Revises: f6a8c0d2e4b6
"""
from alembic import op
import sqlalchemy as sa

revision = 'a7b9c1d3e5f7'
down_revision = 'f6a8c0d2e4b6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('export_tasks',
        sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('username', sa.String(50), nullable=False),
        sa.Column('request_id', sa.String(32), nullable=False),
        sa.Column('request_fingerprint', sa.String(64), nullable=False),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('format', sa.String(8), nullable=False),
        sa.Column('watermark', sa.Boolean(), nullable=False),
        sa.Column('parameters', sa.JSON(), nullable=False),
        sa.Column('question_ids', sa.JSON(), nullable=False),
        sa.Column('total_count', sa.Integer(), nullable=False),
        sa.Column('processed_count', sa.Integer(), nullable=False),
        sa.Column('phase', sa.String(20), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('cancel_requested_at', sa.DateTime(), nullable=True),
        sa.Column('claim_token', sa.String(32), nullable=True),
        sa.Column('runtime_generation', sa.String(32), nullable=False),
        sa.Column('error_code', sa.String(40), nullable=True),
        sa.Column('error_message', sa.String(255), nullable=True),
        sa.Column('result_relative_name', sa.String(255), nullable=True),
        sa.Column('result_filename', sa.String(255), nullable=True),
        sa.Column('result_content_type', sa.String(128), nullable=True),
        sa.Column('result_size_bytes', sa.BigInteger(), nullable=True),
        sa.Column('result_sha256', sa.String(64), nullable=True),
        sa.UniqueConstraint('user_id', 'request_id', name='uq_export_task_user_request'),
        sa.CheckConstraint("status IN ('queued','running','cancelling','succeeded','failed','cancelled','timed_out','expired')", name='ck_export_task_status'),
        sa.CheckConstraint('total_count > 0 AND processed_count >= 0 AND processed_count <= total_count', name='ck_export_task_counts'),
    )
    op.create_index('ix_export_task_queue','export_tasks',['status','created_at','id'])
    op.create_index('ix_export_task_owner','export_tasks',['user_id','created_at','id'])
    table = op.create_table('export_task_admission',
        sa.Column('id',sa.Integer(),primary_key=True,autoincrement=False),
        sa.CheckConstraint('id = 1',name='ck_export_admission_singleton'),
    )
    op.bulk_insert(table,[{'id':1}])


def downgrade():
    raise RuntimeError('Downgrading would discard durable export history')
