"""Five runtime scenarios against a separate PostgreSQL test database; no model calls."""
import os
import importlib.util
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select, func
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from alembic.migration import MigrationContext
from alembic.operations import Operations

from ai_task_manager import agent_memory, agent_runtime, llm
from ai_task_manager.models import (
    Base, User, Task, AgentConversation, AgentTurn, AgentMessage, AgentRun, AgentAction,
    TaskDependency, SchedulePlan, TaskReminder, TaskNotification, ToolReceipt,
)
from ai_task_manager.schemas import AgentDecision
from tests.agent_helpers import call, reply, scripted_model


@pytest.fixture
def runtime_db():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a separate PostgreSQL test database")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or not (parsed.database or "").startswith("ai_task_manager_test"):
        raise RuntimeError("Runtime tests require a separate PostgreSQL test database")
    engine = create_engine(url)
    tables = [model.__table__ for model in
              (User, Task, AgentConversation, AgentTurn, AgentMessage, AgentRun, AgentAction)]
    expanded = [model.__table__ for model in (TaskDependency, SchedulePlan, TaskReminder, TaskNotification, ToolReceipt)]
    Base.metadata.drop_all(engine, tables=expanded)
    Base.metadata.drop_all(engine, tables=tables)
    Base.metadata.create_all(engine, tables=tables[:-2])
    migration_path = Path(__file__).resolve().parents[2] / "src/ai_task_manager/alembic/versions/a41b27d9e850_add_agent_runtime.py"
    spec = importlib.util.spec_from_file_location("runtime_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
    Base.metadata.create_all(engine, tables=expanded)
    with Session(engine) as db:
        db.add_all([User(id=1, username="runtime_alice", email="alice@runtime.test"),
                    User(id=2, username="runtime_bob", email="bob@runtime.test")])
        db.commit()
    yield engine
    engine.dispose()


def start(engine, prompt="安排任务", request_id=None):
    with Session(engine) as db:
        return agent_memory.run_turn(prompt, request_id or uuid4(), None, db, db.get(User, 1))


def resume(engine, run_id, decision=None, user_id=1):
    with Session(engine) as db:
        return agent_runtime.continue_run(db, db.get(User, user_id), UUID(run_id), decision=decision)


def seed_task(engine):
    with Session(engine) as db:
        task = Task(title="待删除任务", user_id=1)
        db.add(task)
        db.commit()
        return task.id


def test_state_persistence_and_original_request_replay(runtime_db, monkeypatch):
    engine = runtime_db
    observed = scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "吃饭", "description": "晚饭"})), reply("已创建吃饭"))
    request_id = uuid4()
    result = start(engine, request_id=request_id)
    assert result["status"] == "completed"
    engine.dispose()
    with Session(engine) as db:
        run = db.get(AgentRun, UUID(result["run_id"]))
        action = db.scalar(select(AgentAction).where(AgentAction.run_id == run.run_id))
        assert run.status == "completed" and run.current_step == 1
        assert action.status == "succeeded" and action.result["title"] == "吃饭"
        assert db.scalar(select(Task)).creation_key == str(action.action_id)
        assert agent_memory.request_receipt(db, 1, request_id)["status"] == "completed"
    retry = start(engine, request_id=request_id)
    assert retry["replayed"] and retry["run_id"] == result["run_id"]
    assert len(observed) == 2


def test_approval_survives_restart_and_executes_once_with_remaining_calls(runtime_db, monkeypatch):
    engine = runtime_db
    task_id = seed_task(engine)
    observed = scripted_model(monkeypatch, reply("",
        call("create_task", {"title": "之前", "description": None}),
        call("delete_task", {"task_id": task_id}),
        call("create_task", {"title": "之后", "description": None})), reply("操作完成"))
    result = start(engine, f"删除任务 {task_id}")
    assert result["status"] == "pending_approval"
    run_id = result["run_id"]
    decision = AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True)
    with Session(engine) as db:
        assert db.get(Task, task_id) is not None
        assert db.scalar(select(func.count()).select_from(Task)) == 2
    engine.dispose()  # All future calls use fresh sessions and DB connections.
    with Session(engine) as db:
        assert len(agent_runtime.get_run(db, 1, UUID(run_id))["pending_approvals"]) == 1
    assert resume(engine, run_id)["status"] == "pending_approval"

    def decide(_):
        try:
            return resume(engine, run_id, decision)["status"]
        except HTTPException as error:
            assert error.status_code == 409
            return "busy"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert "completed" in list(pool.map(decide, range(2)))
    approved = resume(engine, run_id, decision)
    assert approved["status"] == "completed" and approved["replayed"]
    assert len(observed) == 2
    with Session(engine) as db:
        assert db.get(Task, task_id) is None
        assert db.scalars(select(Task.title).order_by(Task.id)).all() == ["之前", "之后"]
        assert all(a.status == "succeeded" for a in db.scalars(select(AgentAction)))
        messages = db.scalars(select(AgentMessage).order_by(AgentMessage.id)).all()
        assert len(messages) == 2 and messages[-1].status == "completed"


def test_rejection_prevents_deletion_and_stops_remaining_operations(runtime_db, monkeypatch):
    engine = runtime_db
    task_id = seed_task(engine)
    observed = scripted_model(monkeypatch, reply("", call("delete_task", {"task_id": task_id}),
                                               call("create_task", {"title": "不应创建"})))
    result = start(engine, f"删除任务 {task_id}")
    decision = AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=False)
    rejected = resume(engine, result["run_id"], decision)
    assert "拒绝" in rejected["answer"]
    assert resume(engine, result["run_id"])["status"] == "completed"
    with Session(engine) as db:
        assert db.get(Task, task_id) is not None
        assert db.scalar(select(func.count()).select_from(Task)) == 1
        assert db.get(AgentAction, decision.action_id).status == "rejected"
    assert len(observed) == 1


def test_ownership_and_approval_arguments_cannot_be_changed(runtime_db, monkeypatch):
    engine = runtime_db
    task_id = seed_task(engine)
    scripted_model(monkeypatch, reply("", call("delete_task", {"task_id": task_id})))
    result = start(engine, f"删除任务 {task_id}")
    decision = AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True)
    with Session(engine) as db, pytest.raises(HTTPException) as error:
        agent_runtime.get_run(db, 2, UUID(result["run_id"]))
    assert error.value.status_code == 404
    for value in (decision, None):
        with pytest.raises(HTTPException) as error:
            resume(engine, result["run_id"], value, user_id=2)
        assert error.value.status_code == 404
    with pytest.raises(ValidationError):
        AgentDecision.model_validate({"action_id": str(decision.action_id), "approve": True,
                                      "arguments": {"task_id": task_id + 1}})
    with Session(engine) as db:
        assert db.get(Task, task_id) is not None


def test_database_rollback_and_uncertain_commit_recovery_do_not_duplicate_writes(runtime_db, monkeypatch):
    engine = runtime_db
    original = llm.execute_tool
    fail_once = True

    def failing_tool(tool, **kwargs):
        nonlocal fail_once
        result = original(tool, **kwargs)
        if fail_once and result.get("title") == "第二项":
            fail_once = False
            raise SQLAlchemyError("Simulated failure after flush")
        return result

    monkeypatch.setattr(llm, "execute_tool", failing_tool)
    scripted_model(monkeypatch, reply("", call("create_task", {"title": "第一项"}),
                                     call("create_task", {"title": "第二项"})), reply("完成"))
    result = start(engine)
    assert result["status"] == "partial_failure"
    assert result["last_error"]["category"] == "uncertain_outcome"
    with Session(engine) as db:
        assert db.scalars(select(Task.title)).all() == ["第一项"]
        assert len(result["successful_actions"]) == 1
    original_commit = Session.commit
    lost_ack = False

    def commit_with_lost_ack(session):
        nonlocal lost_ack
        second = next((a for a in session.identity_map.values() if isinstance(a, AgentAction) and
                       a.status == "succeeded" and a.arguments.get("title") == "第二项"), None)
        original_commit(session)
        if second is not None and not lost_ack:
            lost_ack = True
            raise SQLAlchemyError("Simulated lost commit acknowledgement")

    monkeypatch.setattr(Session, "commit", commit_with_lost_ack)
    engine.dispose()
    retry = resume(engine, result["run_id"])
    assert retry["status"] == "partial_failure" and lost_ack
    final = resume(engine, result["run_id"])
    assert final["status"] == "completed"
    with Session(engine) as db:
        assert db.scalars(select(Task.title).order_by(Task.id)).all() == ["第一项", "第二项"]
        assert db.scalar(select(func.count()).select_from(AgentAction)
                         .where(AgentAction.status == "succeeded")) == 2
