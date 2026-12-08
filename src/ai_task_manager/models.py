# 本文件描述数据库里的表长什么样

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Integer, JSON, String, Text, UniqueConstraint, Uuid, func,
)

from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)

from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

class Base(DeclarativeBase):  # Base继承DeclarativeBase，就获得了 SQLAlchemy ORM 需要的一套能力
    pass

# Python class 是数据库表结构的一份 Python 描述
class Task(Base):
    __tablename__ = "tasks"

    # 属性名: Mapped[Python类型] = mapped_column(
    # 数据库类型,
    # 数据库规则
    # )

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )
    title: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )
    completed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False
    )
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id")
    )
    # 加一列，叫描述
    description: Mapped[str| None] = mapped_column(
        Text,
        nullable=True
    )
    # 加一列，是operation_key
    creation_key: Mapped[str | None] = mapped_column(
    String(64),
    nullable=True,
    )

    priority: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    estimated_duration: Mapped[int | None] = mapped_column(Integer)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
    CheckConstraint("priority BETWEEN 1 AND 4", name="ck_task_priority"),
    CheckConstraint("estimated_duration IS NULL OR estimated_duration > 0", name="ck_task_duration"),
    CheckConstraint("status IN ('pending','in_progress','completed')", name="ck_task_status"),
    CheckConstraint("(completed AND status = 'completed') OR (NOT completed AND status <> 'completed' AND completed_at IS NULL)", name="ck_task_completion"),
    CheckConstraint("(scheduled_start_at IS NULL AND scheduled_end_at IS NULL) OR (scheduled_start_at IS NOT NULL AND scheduled_end_at IS NOT NULL AND scheduled_end_at > scheduled_start_at)", name="ck_task_schedule"),
    UniqueConstraint(
        "user_id",
        "creation_key",     # (user_id, creation_key) 这个组合唯一
        name="uq_tasks_user_creation_key",
    ),
    )

    user:Mapped["User"] = relationship(   # user是在 Task class 上定义的一个属性名字，比如task.user，上面同义
        back_populates="tasks"            # "User" 是类型，即class User(Base)，Task.user 这个属性，里面放的是一个 User 对象，后面可能还有task.user.id
    )                                     #  relationship(...)，管理 Task.user 这个对象关系
                                          # "tasks" 指的是另一边 User class 里的属性名字
                                          # back_populates:反向填充


class User(Base):
    __tablename__ = "users"
    id:Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )
    username:Mapped[str] = mapped_column(
        Text,
        nullable=False,
        unique=True
    )
    email:Mapped[str] = mapped_column(
        Text,
        nullable=False,
        unique=True
    )
    password_hash:Mapped[str| None] = mapped_column(
        Text,
        nullable=True
    )
    tasks: Mapped[list["Task"]] = relationship(     # tasks是User这个class下面定义的一个属性，之所以是复数，因为一个用户可以有多个task
                                                        # relationship()→ Python ORM 对象之间的关系
            back_populates="user" )                      # "user" 指的是另一边 Task class 里的属性名字


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("owner_id", "source_id", name="uq_documents_owner_source"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    source_id: Mapped[str] = mapped_column(Text)
    filename: Mapped[str | None] = mapped_column(Text)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    storage_key: Mapped[str | None] = mapped_column(String(36))


class StoredFileDeletion(Base):
    __tablename__ = "stored_file_deletions"
    storage_key: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        # Shared legacy chunks have a NULL owner and do not require a document row.
        ForeignKeyConstraint(
            ["owner_id", "source_id"],
            ["documents.owner_id", "documents.source_id"],
            name="fk_document_chunks_document",
            ondelete="CASCADE",
        ),
        Index("ix_document_chunks_owner_source", "owner_id", "source_id"),
    )
    id: Mapped[str] = mapped_column(
        Text,
        primary_key=True
    )

    source_id: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )

    text: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )
    page_number: Mapped[int | None] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(
        Vector(1536),
        nullable=False
    )
    owner_id: Mapped[int | None] = mapped_column(
    ForeignKey("users.id"),
    nullable=True,
    index=True,
    )


class AgentConversation(Base):
    __tablename__ = "agent_conversations"
    __table_args__ = (
        UniqueConstraint("id", "owner_id", name="uq_agent_conversation_owner"),
        Index("ix_agent_conversations_owner_updated", "owner_id", "updated_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(100))
    context_memory: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentTurn(Base):
    __tablename__ = "agent_turns"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_id", name="uq_agent_turn_request"),
        UniqueConstraint("id", "conversation_id", name="uq_agent_turn_conversation"),
        ForeignKeyConstraint(
            ["conversation_id", "owner_id"],
            ["agent_conversations.id", "agent_conversations.owner_id"],
            name="fk_agent_turn_conversation_owner",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    __table_args__ = (
        UniqueConstraint("turn_id", "role", name="uq_agent_message_turn_role"),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_agent_message_role"),
        Index("ix_agent_messages_conversation_id_id", "conversation_id", "id"),
        ForeignKeyConstraint(
            ["turn_id", "conversation_id"], ["agent_turns.id", "agent_turns.conversation_id"],
            name="fk_agent_message_turn_conversation",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("agent_conversations.id"), nullable=False)
    turn_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    tool_events: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# JSON on SQLite permits small isolated tests; PostgreSQL stores native JSONB.
_runtime_json = JSON().with_variant(JSONB(), "postgresql")


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_agent_run_request"),
        CheckConstraint("status IN ('running','pending_approval','completed','failed','partial_failure','interrupted')", name="ck_agent_run_status"),
        ForeignKeyConstraint(["conversation_id", "user_id"],
            ["agent_conversations.id", "agent_conversations.owner_id"], name="fk_agent_run_conversation_owner"),
        Index("ix_agent_runs_user_updated", "user_id", "updated_at"),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    conversation_id: Mapped[UUID | None] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="running")
    current_step: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checkpoint: Mapped[dict] = mapped_column(_runtime_json, nullable=False, default=dict)
    last_error: Mapped[dict | None] = mapped_column(_runtime_json)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentAction(Base):
    __tablename__ = "agent_actions"
    __table_args__ = (
        UniqueConstraint("run_id", "tool_call_id", name="uq_agent_action_call"),
        CheckConstraint("status IN ('pending','pending_approval','approved','rejected','running','succeeded','failed')", name="ck_agent_action_status"),
    )
    action_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_runs.run_id", ondelete="CASCADE"), nullable=False)
    tool_call_id: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    arguments: Mapped[dict] = mapped_column(_runtime_json, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    approval_decision: Mapped[bool | None] = mapped_column(Boolean)
    result: Mapped[dict | list | None] = mapped_column(_runtime_json)


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    depends_on_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    __table_args__ = (CheckConstraint("task_id <> depends_on_id", name="ck_dependency_self"),)


class SchedulePlan(Base):
    __tablename__ = "schedule_plans"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    proposal: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskReminder(Base):
    __tablename__ = "task_reminders"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    message: Mapped[str] = mapped_column(Text)
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskNotification(Base):
    __tablename__ = "task_notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    reminder_id: Mapped[int] = mapped_column(ForeignKey("task_reminders.id", ondelete="CASCADE"), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ToolReceipt(Base):
    __tablename__ = "task_tool_receipts"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    operation_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)


# Keep legacy REST and tool writes consistent with the richer task state.
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session
from datetime import timezone


@event.listens_for(Session, "before_flush")
def synchronize_task_state(session, flush_context, instances):
    for task in session.new.union(session.dirty):
        if not isinstance(task, Task):
            continue
        state = inspect(task)
        if state.attrs.status.history.has_changes():
            task.completed = task.status == "completed"
        elif state.attrs.completed.history.has_changes():
            task.status = "completed" if task.completed else "pending"
        if task.completed:
            # Unknown historical completion dates remain NULL until a new transition.
            if state.attrs.completed.history.has_changes() and task.completed_at is None:
                task.completed_at = datetime.now(timezone.utc)
        else:
            task.completed_at = None
