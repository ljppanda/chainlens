"""add eval suite runs

Revision ID: b7d4e2f9c1a3
Revises: e3b8c6a1f4d7
Create Date: 2026-12-04 18:00:00.000000

说明：
- 新增 eval_suite_runs，保存一次完整评测的指标、阈值快照与门禁明细；
- 指标 / 阈值 / 门禁结果用 Text 存 JSON，SQLite 与 MySQL 行为一致；
- 表为新表，无历史数据回填。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7d4e2f9c1a3'
down_revision: Union[str, Sequence[str], None] = 'e3b8c6a1f4d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'eval_suite_runs',
        sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('industry', sa.String(length=64), nullable=False),
        sa.Column('mode', sa.String(length=32), nullable=False),
        sa.Column('samples', sa.Integer(), nullable=False),
        sa.Column('metrics', sa.Text(), nullable=False),
        sa.Column('thresholds', sa.Text(), nullable=False),
        sa.Column('gate', sa.Text(), nullable=False),
        sa.Column('passed', sa.Boolean(), nullable=False),
        sa.Column('source', sa.String(length=255), nullable=False),
        sa.Column('notes', sa.String(length=500), nullable=False),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_eval_suite_runs_industry'), 'eval_suite_runs', ['industry'], unique=False)
    op.create_index(op.f('ix_eval_suite_runs_mode'), 'eval_suite_runs', ['mode'], unique=False)
    op.create_index(op.f('ix_eval_suite_runs_passed'), 'eval_suite_runs', ['passed'], unique=False)
    op.create_index(op.f('ix_eval_suite_runs_created_at'), 'eval_suite_runs', ['created_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_eval_suite_runs_created_at'), table_name='eval_suite_runs')
    op.drop_index(op.f('ix_eval_suite_runs_passed'), table_name='eval_suite_runs')
    op.drop_index(op.f('ix_eval_suite_runs_mode'), table_name='eval_suite_runs')
    op.drop_index(op.f('ix_eval_suite_runs_industry'), table_name='eval_suite_runs')
    op.drop_table('eval_suite_runs')
