"""add stream metrics to agent runs

Revision ID: d1a7f3c5b9e2
Revises: c9d4e2f7a1b8
Create Date: 2026-12-03 14:00:00.000000

说明：
- agent_runs 增加 first_token_ms / tokens_per_second，记录流式问答的首 token
  延迟与报告生成吞吐；
- 历史数据为 NULL，用量看板按非空样本聚合，兼容既有记录。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd1a7f3c5b9e2'
down_revision: Union[str, Sequence[str], None] = 'c9d4e2f7a1b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.add_column(sa.Column('first_token_ms', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('tokens_per_second', sa.Float(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.drop_column('tokens_per_second')
        batch_op.drop_column('first_token_ms')
