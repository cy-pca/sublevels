"""the first schema: every table

Revision ID: 0001
Revises: 
Created: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('accounts',
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('nick', sa.String(length=64), nullable=False),
    sa.Column('password', sa.String(length=255), nullable=False),
    sa.Column('role', sa.String(length=8), nullable=False),
    sa.Column('location_exempt', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.Double(), nullable=True),
    sa.Column('updated_at', sa.Double(), nullable=True),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('analytics',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('hub', sa.String(length=64), nullable=False),
    sa.Column('res', sa.String(length=4), nullable=False),
    sa.Column('t', sa.Double(), nullable=False),
    sa.Column('metric', sa.String(length=128), nullable=False),
    sa.Column('value', sa.Double(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('analytics_by_metric', 'analytics', ['hub', 'res', 'metric', 't'], unique=False)
    op.create_table('bans',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('value', sa.String(length=255), nullable=False),
    sa.Column('start_at', sa.Double(), nullable=False),
    sa.Column('end_at', sa.Double(), nullable=True),
    sa.Column('reason', sa.Text(), nullable=False),
    sa.Column('by_actor', sa.String(length=128), nullable=False),
    sa.Column('client_id', sa.String(length=64), nullable=False),
    sa.Column('extra', sa.JSON(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_bans_value'), 'bans', ['value'], unique=False)
    op.create_table('connections',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('hub', sa.String(length=64), nullable=False),
    sa.Column('opened_at', sa.Double(), nullable=False),
    sa.Column('closed_at', sa.Double(), nullable=True),
    sa.Column('nick', sa.String(length=64), nullable=True),
    sa.Column('account', sa.String(length=64), nullable=True),
    sa.Column('client_id', sa.String(length=64), nullable=True),
    sa.Column('address', sa.String(length=64), nullable=True),
    sa.Column('port', sa.Integer(), nullable=True),
    sa.Column('country', sa.String(length=2), nullable=True),
    sa.Column('region', sa.String(length=128), nullable=True),
    sa.Column('city', sa.String(length=128), nullable=True),
    sa.Column('client', sa.String(length=64), nullable=True),
    sa.Column('version', sa.String(length=32), nullable=True),
    sa.Column('protocol', sa.String(length=16), nullable=True),
    sa.Column('tls', sa.Boolean(), nullable=True),
    sa.Column('bytes_in', sa.BigInteger(), nullable=True),
    sa.Column('bytes_out', sa.BigInteger(), nullable=True),
    sa.Column('pinger', sa.Boolean(), nullable=True),
    sa.Column('close_reason', sa.String(length=128), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_connections_address'), 'connections', ['address'], unique=False)
    op.create_index(op.f('ix_connections_client_id'), 'connections', ['client_id'], unique=False)
    op.create_index(op.f('ix_connections_nick'), 'connections', ['nick'], unique=False)
    op.create_index(op.f('ix_connections_opened_at'), 'connections', ['opened_at'], unique=False)
    op.create_table('documents',
    sa.Column('name', sa.String(length=32), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Double(), nullable=True),
    sa.Column('by_actor', sa.String(length=128), nullable=False),
    sa.PrimaryKeyConstraint('name')
    )
    op.create_table('hublist_entries',
    sa.Column('address', sa.String(length=300), nullable=False),
    sa.Column('state', sa.String(length=16), nullable=False),
    sa.Column('source', sa.String(length=64), nullable=True),
    sa.Column('registered_at', sa.Double(), nullable=True),
    sa.Column('updated_at', sa.Double(), nullable=True),
    sa.Column('last_ping_at', sa.Double(), nullable=True),
    sa.Column('last_ok_at', sa.Double(), nullable=True),
    sa.Column('failing_since', sa.Double(), nullable=True),
    sa.Column('fails', sa.Integer(), nullable=True),
    sa.Column('next_ping_at', sa.Double(), nullable=True),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('name', sa.Text(), nullable=True),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('users', sa.BigInteger(), nullable=True),
    sa.Column('share', sa.BigInteger(), nullable=True),
    sa.Column('min_share', sa.BigInteger(), nullable=True),
    sa.Column('min_slots', sa.BigInteger(), nullable=True),
    sa.Column('max_hubs', sa.BigInteger(), nullable=True),
    sa.Column('max_users', sa.BigInteger(), nullable=True),
    sa.Column('software', sa.Text(), nullable=True),
    sa.Column('owner', sa.Text(), nullable=True),
    sa.Column('operators', sa.BigInteger(), nullable=True),
    sa.Column('bots', sa.BigInteger(), nullable=True),
    sa.Column('country', sa.Text(), nullable=True),
    sa.Column('encoding', sa.Text(), nullable=True),
    sa.Column('kp', sa.Text(), nullable=True),
    sa.Column('topic', sa.Text(), nullable=True),
    sa.Column('errcode', sa.BigInteger(), nullable=True),
    sa.PrimaryKeyConstraint('address')
    )
    op.create_index(op.f('ix_hublist_entries_next_ping_at'), 'hublist_entries', ['next_ping_at'], unique=False)
    op.create_index(op.f('ix_hublist_entries_state'), 'hublist_entries', ['state'], unique=False)
    op.create_table('hublist_pings',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('address', sa.String(length=300), nullable=False),
    sa.Column('at', sa.Double(), nullable=False),
    sa.Column('ok', sa.Boolean(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_hublist_pings_address'), 'hublist_pings', ['address'], unique=False)
    op.create_index(op.f('ix_hublist_pings_at'), 'hublist_pings', ['at'], unique=False)
    op.create_table('meta',
    sa.Column('key', sa.String(length=191), nullable=False),
    sa.Column('value', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('operator_log',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('at', sa.Double(), nullable=False),
    sa.Column('hub', sa.String(length=64), nullable=True),
    sa.Column('action', sa.String(length=32), nullable=True),
    sa.Column('actor', sa.String(length=128), nullable=True),
    sa.Column('target', sa.String(length=255), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('duration', sa.Double(), nullable=True),
    sa.Column('extra', sa.JSON(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_operator_log_action'), 'operator_log', ['action'], unique=False)
    op.create_index(op.f('ix_operator_log_actor'), 'operator_log', ['actor'], unique=False)
    op.create_index(op.f('ix_operator_log_at'), 'operator_log', ['at'], unique=False)
    op.create_index(op.f('ix_operator_log_target'), 'operator_log', ['target'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_operator_log_target'), table_name='operator_log')
    op.drop_index(op.f('ix_operator_log_at'), table_name='operator_log')
    op.drop_index(op.f('ix_operator_log_actor'), table_name='operator_log')
    op.drop_index(op.f('ix_operator_log_action'), table_name='operator_log')
    op.drop_table('operator_log')
    op.drop_table('meta')
    op.drop_index(op.f('ix_hublist_pings_at'), table_name='hublist_pings')
    op.drop_index(op.f('ix_hublist_pings_address'), table_name='hublist_pings')
    op.drop_table('hublist_pings')
    op.drop_index(op.f('ix_hublist_entries_state'), table_name='hublist_entries')
    op.drop_index(op.f('ix_hublist_entries_next_ping_at'), table_name='hublist_entries')
    op.drop_table('hublist_entries')
    op.drop_table('documents')
    op.drop_index(op.f('ix_connections_opened_at'), table_name='connections')
    op.drop_index(op.f('ix_connections_nick'), table_name='connections')
    op.drop_index(op.f('ix_connections_client_id'), table_name='connections')
    op.drop_index(op.f('ix_connections_address'), table_name='connections')
    op.drop_table('connections')
    op.drop_index(op.f('ix_bans_value'), table_name='bans')
    op.drop_table('bans')
    op.drop_index('analytics_by_metric', table_name='analytics')
    op.drop_table('analytics')
    op.drop_table('accounts')
