"""Difficulty assessments: keep B/C/D/E scores, level and basis per question.

Revision ID: e6a8b0c2d4f6
Revises: d5f7a9c1e3b2

《题目认知负荷判档法 v2.4》要求"维度得分与总分须记录在题目索引中"。questions.difficulty
仍只存 1–5 星用于展示与筛选，这张表保存判档过程：四维分、总分、知识点保底、最终档位、
星级、判档依据、判档前的旧难度与题干摘要。纯新增表，不重建任何既有表；
upgrade 识别"表已存在"整体跳过，downgrade 删表（这是可重新计算派生的数据）。
"""
from alembic import op
import sqlalchemy as sa

revision = 'e6a8b0c2d4f6'
down_revision = 'd5f7a9c1e3b2'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    tables = _tables()
    if 'questions' not in tables:
        return  # 空库由更早的 revision 建表
    if 'question_difficulty_assessments' in tables:
        return  # 已是新形状
    op.create_table(
        'question_difficulty_assessments',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('question_id', sa.Integer(),
                  sa.ForeignKey('questions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('method', sa.String(length=32), nullable=False,
                  server_default='cognitive_load_v2.4'),
        sa.Column('b', sa.Integer(), nullable=True),
        sa.Column('c', sa.Integer(), nullable=True),
        sa.Column('d', sa.Integer(), nullable=True),
        sa.Column('e', sa.Integer(), nullable=True),
        sa.Column('total', sa.Integer(), nullable=True),
        sa.Column('knowledge_points', sa.Integer(), nullable=True),
        sa.Column('k_floor', sa.String(length=2), nullable=True),
        sa.Column('level', sa.String(length=8), nullable=True),
        sa.Column('stars', sa.Integer(), nullable=True),
        sa.Column('basis', sa.Text(), nullable=True),
        sa.Column('skipped', sa.String(length=200), nullable=True),
        sa.Column('old_difficulty', sa.Integer(), nullable=True),
        sa.Column('source_hash', sa.String(length=64), nullable=True),
        sa.Column('model', sa.String(length=64), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('question_id', name='uq_difficulty_question'),
    )
    op.create_index('ix_difficulty_level', 'question_difficulty_assessments', ['level'])
    op.create_index('ix_difficulty_method', 'question_difficulty_assessments', ['method'])


def downgrade():
    if 'question_difficulty_assessments' in _tables():
        op.drop_index('ix_difficulty_method', table_name='question_difficulty_assessments')
        op.drop_index('ix_difficulty_level', table_name='question_difficulty_assessments')
        op.drop_table('question_difficulty_assessments')
