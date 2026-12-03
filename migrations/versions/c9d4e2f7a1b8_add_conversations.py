"""add conversations and messages

Revision ID: c9d4e2f7a1b8
Revises: b7f2c1a9d3e4
Create Date: 2026-12-03 10:00:00.000000

说明：
- 新增 conversations / conversation_messages，支撑多轮会话与历史回放；
- agent_runs 增加 conversation_id，运行记录可回到所属会话；
- 新建表使用 BigInteger().with_variant(Integer, 'sqlite')，本地 SQLite 与
  生产 MySQL 都能执行；agent_runs 的加列使用 batch_alter_table。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c9d4e2f7a1b8'
down_revision: Union[str, Sequence[str], None] = 'b7f2c1a9d3e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PK = sa.BigInteger().with_variant(sa.Integer(), 'sqlite')


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'conversations',
        sa.Column('id', _PK, autoincrement=True, nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('username', sa.String(length=64), nullable=False, server_default=''),
        sa.Column('title', sa.String(length=200), nullable=False, server_default=''),
        sa.Column('industry', sa.String(length=64), nullable=False, server_default=''),
        sa.Column('message_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_question', sa.String(length=500), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_conversations_user_id'), 'conversations', ['user_id'], unique=False)
    op.create_index(op.f('ix_conversations_industry'), 'conversations', ['industry'], unique=False)
    op.create_index(op.f('ix_conversations_created_at'), 'conversations', ['created_at'], unique=False)
    op.create_index(op.f('ix_conversations_updated_at'), 'conversations', ['updated_at'], unique=False)

    op.create_table(
        'conversation_messages',
        sa.Column('id', _PK, autoincrement=True, nullable=False),
        sa.Column('conversation_id', sa.BigInteger(), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('run_id', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_conversation_messages_conversation_id'),
        'conversation_messages',
        ['conversation_id'],
        unique=False,
    )

    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.add_column(sa.Column('conversation_id', sa.BigInteger(), nullable=True))
    op.create_index(op.f('ix_agent_runs_conversation_id'), 'agent_runs', ['conversation_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_agent_runs_conversation_id'), table_name='agent_runs')
    with op.batch_alter_table('agent_runs') as batch_op:
        batch_op.drop_column('conversation_id')

    op.drop_index(op.f('ix_conversation_messages_conversation_id'), table_name='conversation_messages')
    op.drop_table('conversation_messages')

    op.drop_index(op.f('ix_conversations_updated_at'), table_name='conversations')
    op.drop_index(op.f('ix_conversations_created_at'), table_name='conversations')
    op.drop_index(op.f('ix_conversations_industry'), table_name='conversations')
    op.drop_index(op.f('ix_conversations_user_id'), table_name='conversations')
    op.drop_table('conversations')
