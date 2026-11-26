"""Add optimistic paper versions without rewriting historical question lists."""
from alembic import op
import sqlalchemy as sa
from app.exceptions import MigrationAuditRequiredError

revision = 'd3e5f7a9b1c2'
down_revision = 'c2d4e6f8a0b1'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if 'version' in {column['name'] for column in sa.inspect(bind).get_columns('papers')}:
        raise MigrationAuditRequiredError('Preexisting paper version requires manual audit')
    op.add_column('papers', sa.Column('version', sa.Integer(), nullable=False, server_default='1'))


def downgrade():
    raise RuntimeError('Downgrading would lose paper concurrency versions')
