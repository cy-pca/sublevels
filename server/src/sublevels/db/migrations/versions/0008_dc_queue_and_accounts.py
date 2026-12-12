"""each account's DC proxy queue and settings (FU2)

Revision ID: 0008
Revises: 0007
Created: 2026-12-11

dc_queue: each account's downloads, so that a download into TX.WTF storage goes on while its
client is away and after a restart (CLIENT_FILES Q1). dc_accounts: each account's download folder
and share roots. Both are keyed by the TX.WTF user id: TX.WTF usernames are case-sensitive while
NMDC nicks fold, so "Joe" and "joe" are two accounts; the username is kept for display only.
"""

import sqlalchemy as sa
from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('dc_queue',
    sa.Column('user_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('username', sa.String(length=191), nullable=False),
    sa.Column('tth', sa.String(length=39), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('folder', sa.Text(), nullable=False),
    sa.Column('sources', sa.Text(), nullable=False),
    sa.Column('state', sa.String(length=16), nullable=False),
    sa.Column('tries', sa.Integer(), nullable=False),
    sa.Column('added_at', sa.Double(), nullable=False),
    sa.Column('error', sa.Text(), nullable=False),
    sa.Column('failed', sa.Text(), nullable=False),
    sa.Column('result', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('user_id', 'id')
    )
    op.create_index(op.f('ix_dc_queue_state'), 'dc_queue', ['state'], unique=False)
    op.create_table('dc_accounts',
    sa.Column('user_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('username', sa.String(length=191), nullable=False),
    sa.Column('downloads_folder', sa.Text(), nullable=False),
    sa.Column('share_roots', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Double(), nullable=False),
    sa.PrimaryKeyConstraint('user_id')
    )


def downgrade() -> None:
    op.drop_table('dc_accounts')
    op.drop_index(op.f('ix_dc_queue_state'), table_name='dc_queue')
    op.drop_table('dc_queue')
