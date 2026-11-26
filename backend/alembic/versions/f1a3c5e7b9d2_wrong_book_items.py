"""Manual wrong book items.

Revision ID: f1a3c5e7b9d2
Revises: c9d1e3f5a7b2
"""
from alembic import op
import sqlalchemy as sa

revision = 'f1a3c5e7b9d2'
down_revision = 'c9d1e3f5a7b2'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    if 'wrong_book_items' in _tables():
        return
    op.create_table(
        'wrong_book_items',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('question_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['question_id'], ['questions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'question_id', name='uq_wrong_book_user_question'),
    )
    op.create_index('ix_wrong_book_user_created', 'wrong_book_items', ['user_id', 'created_at'])


def downgrade():
    if 'wrong_book_items' in _tables():
        op.drop_table('wrong_book_items')
