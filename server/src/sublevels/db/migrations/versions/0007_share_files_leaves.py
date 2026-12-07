"""share_files.leaves

Revision ID: 0007
Revises: 0006
Created: 2026-12-07

share_files.leaves: each shared file's tthl leaves, stored with its TTH at index time, so that a
tthl request is answered from here and never hashes the file again.
"""

import sqlalchemy as sa
from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('share_files', schema=None) as batch_op:
        batch_op.add_column(sa.Column('leaves', sa.LargeBinary(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('share_files', schema=None) as batch_op:
        batch_op.drop_column('leaves')

