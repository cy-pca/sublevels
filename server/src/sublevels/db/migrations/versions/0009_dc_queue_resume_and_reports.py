"""the DC proxy queue's priority, resume and reports (FU2b)

Revision ID: 0009
Revises: 0008
Created: 2026-12-12

dc_queue gains each download's priority (-1 low, 0 normal, 1 high), the bytes verified so far
(kept in its partial file between attempts), when it started and finished, and when it was last
paused (a paused one expires 7 days after). All nullable: a row from before reads as normal
priority, nothing verified, no times.
"""

import sqlalchemy as sa
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('dc_queue', schema=None) as batch_op:
        batch_op.add_column(sa.Column('priority', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('done_bytes', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('started_at', sa.Double(), nullable=True))
        batch_op.add_column(sa.Column('finished_at', sa.Double(), nullable=True))
        batch_op.add_column(sa.Column('paused_at', sa.Double(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('dc_queue', schema=None) as batch_op:
        batch_op.drop_column('paused_at')
        batch_op.drop_column('finished_at')
        batch_op.drop_column('started_at')
        batch_op.drop_column('done_bytes')
        batch_op.drop_column('priority')
