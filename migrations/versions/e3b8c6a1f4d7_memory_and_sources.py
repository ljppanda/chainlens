"""add conversation summary and run sources

Revision ID: e3b8c6a1f4d7
Revises: d1a7f3c5b9e2
Create Date: 2026-12-03 16:00:00.000000

说明：
- conversations 增加滚动摘要与摘要点，支撑长会话记忆压缩；
- agent_runs 增加引用来源 JSON，支撑报告 [S1] 引用溯源；
- 列均为可空，既有数据无需回填，读取侧按空值兼容。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e3b8c6a1f4d7'
down_revision: Union[str, Sequence[str], None] = 'd1a7f3c5b9e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('conversations') as batch_op:
        batch_op.add_column(sa.Column('summary', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('summary_upto_id', sa.BigInteger(), nullable=True))

    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.add_column(sa.Column('sources', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.drop_column('sources')

    with op.batch_alter_table('conversations') as batch_op:
        batch_op.drop_column('summary_upto_id')
        batch_op.drop_column('summary')
