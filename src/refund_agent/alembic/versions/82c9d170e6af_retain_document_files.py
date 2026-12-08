"""Associate retained PDFs and persist deferred deletion receipts."""
from alembic import op
import sqlalchemy as sa

revision = '82c9d170e6af'
down_revision = '6d2b71c83a40'
branch_labels = None
depends_on = None

def upgrade():
    op.add_column('documents', sa.Column('storage_key', sa.String(36), nullable=True))
    op.create_table('stored_file_deletions',
        sa.Column('storage_key',sa.String(36),primary_key=True),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))

def downgrade():
    op.drop_table('stored_file_deletions')
    op.drop_column('documents','storage_key')
