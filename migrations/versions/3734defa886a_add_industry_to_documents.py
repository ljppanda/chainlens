"""add industry to documents

Revision ID: 3734defa886a
Revises: 816f07f90ae9
Create Date: 2026-12-01 09:37:41.777194

说明：
- 多行业共库时，文档需要记录所属行业包；
- 先带 server_default 添加，兼容已有数据（历史文档默认为 lithium），
  随后移除默认值，强制由应用显式写入；
- 使用 batch_alter_table 以便在 SQLite（本地）与 MySQL（生产）都能执行。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3734defa886a'
down_revision: Union[str, Sequence[str], None] = '816f07f90ae9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'documents',
        sa.Column('industry', sa.String(length=64), nullable=False, server_default='lithium'),
    )
    op.create_index(op.f('ix_documents_industry'), 'documents', ['industry'], unique=False)
    with op.batch_alter_table('documents') as batch_op:
        batch_op.alter_column('industry', server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_documents_industry'), table_name='documents')
    op.drop_column('documents', 'industry')
