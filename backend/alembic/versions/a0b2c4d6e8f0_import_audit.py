"""Add source and accounting snapshots without inventing historical provenance.

Revision ID: a0b2c4d6e8f0
Revises: c9d1e3f5a7b9
"""
from alembic import op
import sqlalchemy as sa

revision = 'a0b2c4d6e8f0'
down_revision = 'c9d1e3f5a7b9'
branch_labels = None
depends_on = None


def upgrade():
    additions = {'imports': [('owner_id', sa.Integer()), ('source_digest', sa.String(64)),
        ('source_kind', sa.String(20)), ('backup_id', sa.Integer()),
        ('duplicates_skipped', sa.Integer()), ('errors', sa.JSON())],
        'smart_doc_sessions': [('source_digest', sa.String(64))],
        'smart_text_drafts': [('source_digest', sa.String(64))]}
    pending = []
    for table, fields in additions.items():
        existing = {c['name']: c for c in sa.inspect(op.get_bind()).get_columns(table)}
        for name, kind in fields:
            if name not in existing:
                pending.append((table, name, kind))
            else:
                column = existing[name]
                if not column['nullable'] or not isinstance(column['type'], type(kind)) or (
                    isinstance(kind, sa.String) and column['type'].length != kind.length
                ):
                    raise RuntimeError(f'Existing {table}.{name} requires manual schema audit')
    for table, name, kind in pending:
        op.add_column(table, sa.Column(name, kind, nullable=True))
    # A backup ID is recoverable by exact path; owners and source bytes are not.
    op.execute(sa.text('UPDATE imports SET backup_id = (SELECT MIN(id) FROM backups WHERE backups.path = imports.backup_path) WHERE backup_id IS NULL AND backup_path IS NOT NULL AND (SELECT COUNT(*) FROM backups WHERE backups.path = imports.backup_path) = 1'))


def downgrade():
    raise RuntimeError('Downgrading would lose import provenance and accounting')
