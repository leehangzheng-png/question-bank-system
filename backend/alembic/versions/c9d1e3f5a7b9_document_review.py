"""Versioned document review with immutable source snapshots and batch receipts."""
from alembic import op
import sqlalchemy as sa
revision='c9d1e3f5a7b9'
down_revision='b8c0d2e4f6a8'
branch_labels=None
depends_on=None

def upgrade():
 op.add_column('smart_doc_sessions',sa.Column('review_version',sa.Integer(),nullable=False,server_default='1'))
 op.add_column('smart_doc_sessions',sa.Column('review_state',sa.JSON(),nullable=False,server_default='{}'))

def downgrade():
 raise RuntimeError('Downgrade would discard persisted human reviews and import receipts')
