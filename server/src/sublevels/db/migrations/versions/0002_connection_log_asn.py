"""the connection log's ASN (P11 section 6.5)

Revision ID: 0002
Revises: 0001
Created: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('connections', schema=None) as batch_op:
        batch_op.add_column(sa.Column('asn', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('asn_org', sa.String(length=128), nullable=True))
        batch_op.create_index(batch_op.f('ix_connections_asn'), ['asn'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('connections', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_connections_asn'))
        batch_op.drop_column('asn_org')
        batch_op.drop_column('asn')

