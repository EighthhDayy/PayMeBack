"""Persist Agent conversations, messages and idempotent request receipts."""

from alembic import op
import sqlalchemy as sa


revision = "6d2b71c83a40"
down_revision = "3c7a1f5e9b24"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("id", "owner_id", name="uq_agent_conversation_owner"),
    )
    op.create_index("ix_agent_conversations_owner_updated", "agent_conversations", ["owner_id", "updated_at", "id"])
    op.create_table(
        "agent_turns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_hash", sa.String(64), nullable=False),
        sa.Column("response", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("owner_id", "request_id", name="uq_agent_turn_request"),
        sa.UniqueConstraint("id", "conversation_id", name="uq_agent_turn_conversation"),
        sa.ForeignKeyConstraint(
            ["conversation_id", "owner_id"], ["agent_conversations.id", "agent_conversations.owner_id"],
            name="fk_agent_turn_conversation_owner",
        ),
    )
    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("agent_conversations.id"), nullable=False),
        sa.Column("turn_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("tool_events", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("turn_id", "role", name="uq_agent_message_turn_role"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_agent_message_role"),
        sa.ForeignKeyConstraint(
            ["turn_id", "conversation_id"], ["agent_turns.id", "agent_turns.conversation_id"],
            name="fk_agent_message_turn_conversation",
        ),
    )
    op.create_index("ix_agent_messages_conversation_id_id", "agent_messages", ["conversation_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_agent_messages_conversation_id_id", table_name="agent_messages")
    op.drop_table("agent_messages")
    op.drop_table("agent_turns")
    op.drop_index("ix_agent_conversations_owner_updated", table_name="agent_conversations")
    op.drop_table("agent_conversations")
