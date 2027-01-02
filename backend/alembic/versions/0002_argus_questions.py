"""questions to ARGUS

Revision ID: 0002
Revises: 0001
Create Date: 2027-01-02
"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('argus_questions',
    sa.Column('answer_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('question_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('person_id', sa.UUID(as_uuid=False), nullable=False),
    sa.Column('scope', sa.String(), nullable=True),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['answer_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['question_id'], ['messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['person_id'], ['persons.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('answer_id')
    )
    op.create_index(op.f('ix_argus_questions_question_id'), 'argus_questions', ['question_id'], unique=False)
    op.create_index(op.f('ix_argus_questions_person_id'), 'argus_questions', ['person_id'], unique=False)
    op.create_index(op.f('ix_argus_questions_created_at'), 'argus_questions', ['created_at'], unique=False)


def downgrade() -> None:
    op.drop_table('argus_questions')
