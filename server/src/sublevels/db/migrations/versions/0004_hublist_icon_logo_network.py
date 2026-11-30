"""hub-list entries' icon, logo and network (P10 section 4)

Revision ID: 0004
Revises: 0003
Created: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('hublist_entries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('icon', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('logo', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('network', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('hublist_entries', schema=None) as batch_op:
        batch_op.drop_column('network')
        batch_op.drop_column('logo')
        batch_op.drop_column('icon')
