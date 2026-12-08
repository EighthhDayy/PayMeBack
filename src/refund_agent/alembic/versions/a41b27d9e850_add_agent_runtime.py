"""Persist resumable Agent runs and immutable tool operations."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "a41b27d9e850"
down_revision = "82c9d170e6af"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("agent_runs",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conversation_id", sa.Uuid()),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("current_step", sa.Integer(), nullable=False),
        sa.Column("checkpoint", JSONB(), nullable=False),
        sa.Column("last_error", JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "request_id", name="uq_agent_run_request"),
        sa.CheckConstraint("status IN ('running','pending_approval','completed','failed','partial_failure','interrupted')", name="ck_agent_run_status"),
        sa.ForeignKeyConstraint(["conversation_id", "user_id"],
            ["agent_conversations.id", "agent_conversations.owner_id"], name="fk_agent_run_conversation_owner"))
    op.create_index("ix_agent_runs_user_updated", "agent_runs", ["user_id", "updated_at"])
    op.create_table("agent_actions",
        sa.Column("action_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("tool_call_id", sa.Text(), nullable=False),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("arguments", JSONB(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("approval_decision", sa.Boolean()),
        sa.Column("result", JSONB()),
        sa.UniqueConstraint("run_id", "tool_call_id", name="uq_agent_action_call"),
        sa.CheckConstraint("status IN ('pending','pending_approval','approved','rejected','running','succeeded','failed')", name="ck_agent_action_status"))


def downgrade():
    op.drop_table("agent_actions")
    op.drop_index("ix_agent_runs_user_updated", table_name="agent_runs")
    op.drop_table("agent_runs")
