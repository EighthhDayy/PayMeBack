"""Task planning, dependencies, durable reminders and tool receipts."""
from alembic import op
import sqlalchemy as sa

revision = "c8d142e9a760"
down_revision = "b5c372f91864"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("priority", sa.Integer(), nullable=False, server_default="2"))
    op.add_column("tasks", sa.Column("status", sa.String(16), nullable=False, server_default="pending"))
    op.add_column("tasks", sa.Column("estimated_duration", sa.Integer()))
    for name in ("due_at", "scheduled_start_at", "scheduled_end_at", "completed_at"):
        op.add_column("tasks", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("tasks", sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.execute("UPDATE tasks SET status = 'completed' WHERE completed = true")
    # Old completion timestamps are unknown; do not manufacture historical evidence.
    for name, expression in (
        ("ck_task_priority", "priority BETWEEN 1 AND 4"),
        ("ck_task_duration", "estimated_duration IS NULL OR estimated_duration > 0"),
        ("ck_task_status", "status IN ('pending','in_progress','completed')"),
        ("ck_task_completion", "(completed AND status = 'completed') OR (NOT completed AND status <> 'completed' AND completed_at IS NULL)"),
        ("ck_task_schedule", "(scheduled_start_at IS NULL AND scheduled_end_at IS NULL) OR (scheduled_start_at IS NOT NULL AND scheduled_end_at IS NOT NULL AND scheduled_end_at > scheduled_start_at)"),
    ):
        op.create_check_constraint(name, "tasks", expression)
    op.create_table("task_dependencies",
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("depends_on_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
        sa.CheckConstraint("task_id <> depends_on_id", name="ck_dependency_self"))
    op.create_table("schedule_plans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("proposal", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("applied_at", sa.DateTime(timezone=True)))
    op.create_index("ix_schedule_plans_user_id", "schedule_plans", ["user_id"])
    op.create_table("task_reminders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("remind_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)))
    op.create_index("ix_task_reminders_user_id", "task_reminders", ["user_id"])
    op.create_index("ix_task_reminders_remind_at", "task_reminders", ["remind_at"])
    op.create_table("task_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reminder_id", sa.Integer(), sa.ForeignKey("task_reminders.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index("ix_task_notifications_user_id", "task_notifications", ["user_id"])
    op.create_table("task_tool_receipts",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("operation_key", sa.String(128), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False))


def downgrade():
    for table in ("task_tool_receipts", "task_notifications", "task_reminders", "schedule_plans", "task_dependencies"):
        op.drop_table(table)
    for name in ("ck_task_schedule", "ck_task_completion", "ck_task_status", "ck_task_duration", "ck_task_priority"):
        op.drop_constraint(name, "tasks", type_="check")
    for name in ("created_at", "completed_at", "scheduled_end_at", "scheduled_start_at", "due_at", "estimated_duration", "status", "priority"):
        op.drop_column("tasks", name)
