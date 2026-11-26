"""Fence duplicate grading and retain idempotent submission receipts.

Historical duplicates are reported, never deleted or chosen automatically.
"""
from alembic import op
import sqlalchemy as sa
from app.exceptions import MigrationAuditRequiredError

revision = 'c2d4e6f8a0b1'
down_revision = 'b1c3d5e7f9a0'
branch_labels = None
depends_on = None

QUESTION_INDEX = 'uq_practice_answer_session_question'
SUBMISSION_INDEX = 'uq_practice_answer_session_submission'


def upgrade():
    bind = op.get_bind()
    table = sa.table('practice_answers', sa.column('session_id', sa.Integer()),
                     sa.column('question_id', sa.Integer()))
    duplicates = bind.execute(sa.select(table.c.session_id, table.c.question_id,
        sa.func.count().label('count')).group_by(table.c.session_id, table.c.question_id)
        .having(sa.func.count() > 1).order_by(table.c.session_id, table.c.question_id).limit(20)).all()
    if duplicates:
        details = '; '.join(f'session={row.session_id}, question={row.question_id}, count={row.count}'
                            for row in duplicates)
        raise MigrationAuditRequiredError('Historical duplicate practice answers require manual audit; no rows removed: ' + details)
    inspector = sa.inspect(bind)
    columns = {column['name'] for column in inspector.get_columns('practice_answers')}
    indices = {index['name'] for index in inspector.get_indexes('practice_answers')}
    if columns & {'submission_id', 'submission_hash', 'result_snapshot'} or indices & {QUESTION_INDEX, SUBMISSION_INDEX}:
        raise MigrationAuditRequiredError('Preexisting practice receipt schema requires manual audit')
    op.add_column('practice_answers', sa.Column('submission_id', sa.String(32), nullable=True))
    op.add_column('practice_answers', sa.Column('submission_hash', sa.String(64), nullable=True))
    op.add_column('practice_answers', sa.Column('result_snapshot', sa.JSON(), nullable=True))
    op.create_index(QUESTION_INDEX, 'practice_answers', ['session_id', 'question_id'], unique=True)
    op.create_index(SUBMISSION_INDEX, 'practice_answers', ['session_id', 'submission_id'], unique=True)


def downgrade():
    raise RuntimeError('Downgrading would lose practice submission receipts')
