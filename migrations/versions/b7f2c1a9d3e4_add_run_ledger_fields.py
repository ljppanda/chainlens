"""add run ledger fields to agent_runs

Revision ID: b7f2c1a9d3e4
Revises: 3734defa886a
Create Date: 2026-12-02 10:00:00.000000

说明：
- agent_runs 从“只存问答”扩展为运行账本：用户、模式、耗时、token、成本、反馈；
- 新列全部带 server_default，兼容已有数据；使用 batch_alter_table 以同时支持
  SQLite（本地）与 MySQL（生产）；
- 为历史列表与用量聚合补 user_id / status / created_at 索引。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7f2c1a9d3e4'
down_revision: Union[str, Sequence[str], None] = '3734defa886a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.add_column(sa.Column('request_id', sa.String(length=64), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('user_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('username', sa.String(length=64), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('industry', sa.String(length=64), nullable=False, server_default=''))
        batch_op.add_column(
            sa.Column('retrieval_mode', sa.String(length=32), nullable=False, server_default='hybrid')
        )
        batch_op.add_column(sa.Column('status', sa.String(length=32), nullable=False, server_default='ok'))
        batch_op.add_column(sa.Column('rounds', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('citations', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('prompt_tokens', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('completion_tokens', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('cached', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('feedback', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('feedback_note', sa.String(length=1000), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('error', sa.String(length=1000), nullable=False, server_default=''))

    op.create_index(op.f('ix_agent_runs_user_id'), 'agent_runs', ['user_id'], unique=False)
    op.create_index(op.f('ix_agent_runs_status'), 'agent_runs', ['status'], unique=False)
    op.create_index(op.f('ix_agent_runs_created_at'), 'agent_runs', ['created_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_agent_runs_created_at'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_status'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_user_id'), table_name='agent_runs')
    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.drop_column('error')
        batch_op.drop_column('feedback_note')
        batch_op.drop_column('feedback')
        batch_op.drop_column('cached')
        batch_op.drop_column('completion_tokens')
        batch_op.drop_column('prompt_tokens')
        batch_op.drop_column('citations')
        batch_op.drop_column('rounds')
        batch_op.drop_column('status')
        batch_op.drop_column('retrieval_mode')
        batch_op.drop_column('industry')
        batch_op.drop_column('username')
        batch_op.drop_column('user_id')
        batch_op.drop_column('request_id')
