"""Durable image drafts, owned assets and cross-worker reclamation fence."""
from alembic import op
import sqlalchemy as sa
revision='b8c0d2e4f6a8'
down_revision='a7b9c1d3e5f7'
branch_labels=None
depends_on=None


def upgrade():
    op.add_column("questions", sa.Column("image_revision", sa.Integer(), nullable=False, server_default="0"))
    op.create_table('image_drafts',
        sa.Column('id',sa.String(32),primary_key=True),
        sa.Column('user_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('question_id',sa.Integer()),sa.Column('base_updated_at',sa.DateTime()),sa.Column('base_revision',sa.Integer()),
        sa.Column('status',sa.String(16),nullable=False),sa.Column('created_at',sa.DateTime(),nullable=False),
        sa.Column('expires_at',sa.DateTime(),nullable=False),
        sa.CheckConstraint("status IN ('active','saved','cancelled')",name='ck_image_draft_status'))
    op.create_index('ix_image_drafts_expires_at','image_drafts',['expires_at'])
    op.create_table('image_assets',
        sa.Column('path',sa.String(512),primary_key=True),
        sa.Column('user_id',sa.Integer(),sa.ForeignKey('users.id')),
        sa.Column('draft_id',sa.String(32),sa.ForeignKey('image_drafts.id')),
        sa.Column('status',sa.String(16),nullable=False),sa.Column('lease_until',sa.DateTime(),nullable=False),
        sa.Column('created_at',sa.DateTime(),nullable=False),sa.Column('attempts',sa.Integer(),nullable=False),
        sa.Column('last_error',sa.String(255)),
        sa.CheckConstraint("status IN ('writing','ready','deleting','deleted')",name='ck_image_asset_status'))
    op.create_index('ix_image_asset_reap','image_assets',['status','lease_until'])
    table=op.create_table('image_asset_lock',sa.Column('id',sa.Integer(),primary_key=True,autoincrement=False),
        sa.Column('version',sa.Integer(),nullable=False),sa.CheckConstraint('id = 1',name='ck_image_asset_lock_singleton'))
    op.bulk_insert(table,[{'id':1,'version':0}])


def downgrade():
    raise RuntimeError('Downgrading would discard durable image ownership and reclamation history')
