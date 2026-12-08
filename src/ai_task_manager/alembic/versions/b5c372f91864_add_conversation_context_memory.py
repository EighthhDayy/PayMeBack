"""Store source-backed context summaries on their owning conversation."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "b5c372f91864"
down_revision = "a41b27d9e850"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_conversations", sa.Column("context_memory", JSONB(), nullable=True))


def downgrade():
    op.drop_column("agent_conversations", "context_memory")
