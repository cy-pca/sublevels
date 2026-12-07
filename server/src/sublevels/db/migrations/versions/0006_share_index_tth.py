"""the share index's TTH cache (D20 F2)

Revision ID: 0006
Revises: 0005
Created: 2026-12-07

share_files: each shared TX.WTF file's TTH, cached by (user, file) with the SHA-256 it was
computed from, until TX.WTF keeps content hashes (cy-pca/txwtf#45).
"""

import sqlalchemy as sa
from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('share_files',
    sa.Column('user_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('file_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=False),
    sa.Column('tth', sa.String(length=39), nullable=False),
    sa.Column('hashed_at', sa.Double(), nullable=False),
    sa.PrimaryKeyConstraint('user_id', 'file_id')
    )
    with op.batch_alter_table('share_files', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_share_files_tth'), ['tth'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('share_files', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_share_files_tth'))

    op.drop_table('share_files')
