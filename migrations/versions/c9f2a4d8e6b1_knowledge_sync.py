"""add knowledge sync

Revision ID: c9f2a4d8e6b1
Revises: b7d4e2f9c1a3
Create Date: 2026-12-05 10:00:00.000000

说明：
- documents 增加 source_key，作为文件同步的稳定来源键；历史数据为 NULL，
  首次同步按 uri 自动认领；
- 新增 knowledge_jobs，记录增量 / 全量同步的状态与计数；
- 新表为空，无需回填。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c9f2a4d8e6b1'
down_revision: Union[str, Sequence[str], None] = 'b7d4e2f9c1a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('documents') as batch_op:
        batch_op.add_column(sa.Column('source_key', sa.String(length=512), nullable=True))
        batch_op.create_index(batch_op.f('ix_documents_source_key'), ['source_key'], unique=True)

    op.create_table(
        'knowledge_jobs',
        sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('industry', sa.String(length=64), nullable=False),
        sa.Column('mode', sa.String(length=16), nullable=False),
        sa.Column('trigger', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('documents_added', sa.Integer(), nullable=False),
        sa.Column('documents_updated', sa.Integer(), nullable=False),
        sa.Column('documents_skipped', sa.Integer(), nullable=False),
        sa.Column('documents_removed', sa.Integer(), nullable=False),
        sa.Column('documents_failed', sa.Integer(), nullable=False),
        sa.Column('chunks_added', sa.Integer(), nullable=False),
        sa.Column('entities_added', sa.Integer(), nullable=False),
        sa.Column('relations_added', sa.Integer(), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.Column('message', sa.String(length=500), nullable=False),
        sa.Column('detail', sa.Text(), nullable=False),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_knowledge_jobs_industry'), 'knowledge_jobs', ['industry'], unique=False)
    op.create_index(op.f('ix_knowledge_jobs_mode'), 'knowledge_jobs', ['mode'], unique=False)
    op.create_index(op.f('ix_knowledge_jobs_status'), 'knowledge_jobs', ['status'], unique=False)
    op.create_index(op.f('ix_knowledge_jobs_started_at'), 'knowledge_jobs', ['started_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_knowledge_jobs_started_at'), table_name='knowledge_jobs')
    op.drop_index(op.f('ix_knowledge_jobs_status'), table_name='knowledge_jobs')
    op.drop_index(op.f('ix_knowledge_jobs_mode'), table_name='knowledge_jobs')
    op.drop_index(op.f('ix_knowledge_jobs_industry'), table_name='knowledge_jobs')
    op.drop_table('knowledge_jobs')

    with op.batch_alter_table('documents') as batch_op:
        batch_op.drop_index(batch_op.f('ix_documents_source_key'))
        batch_op.drop_column('source_key')
