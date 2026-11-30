"""the connection log's login time and refusal reason (P11 section 6.3)

Revision ID: 0003
Revises: 0002
Created: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('connections', schema=None) as batch_op:
        batch_op.add_column(sa.Column('online_at', sa.Double(), nullable=True))
        batch_op.add_column(sa.Column('refusal', sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('connections', schema=None) as batch_op:
        batch_op.drop_column('refusal')
        batch_op.drop_column('online_at')
