"""Executable contract, constraint, transaction, Harness and delivery regressions."""
import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_task_manager import llm, agent_runtime
from ai_task_manager.models import (
    Base, User, Task, TaskDependency, SchedulePlan, TaskReminder, TaskNotification, ToolReceipt,
    AgentRun, AgentAction, AgentConversation, AgentTurn, AgentMessage,
)
from ai_task_manager.task_tool_contracts import CONTRACTS, DESCRIPTIONS, validate_arguments, tool_risk
from ai_task_manager.tool_schemas import tools
from ai_task_manager.task_tools import now, stamp, utc
from ai_task_manager.reminders import enqueue_due, deliver_in_session
from ai_task_manager.schemas import AgentDecision
from tests.agent_helpers import call, reply, scripted_model


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread":False}, poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def enable_fks(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")
    tables = [model.__table__ for model in (User, Task, TaskDependency, SchedulePlan, TaskReminder,
        TaskNotification, ToolReceipt, AgentConversation, AgentTurn, AgentMessage, AgentRun, AgentAction)]
    Base.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        session.add_all([User(id=1, username="a", email="a@test"), User(id=2, username="b", email="b@test")])
        session.commit()
        yield session
    engine.dispose()


def execute(db, name, arguments, *, user=1, key=None):
    return llm.execute_tool(call(name, arguments), db=db, current_user=db.get(User, user), operation_key=key)


def seed(db, title="task", user=1, **attributes):
    task = Task(user_id=user, title=title, **attributes)
    db.add(task)
    db.commit()
    return task.id


def window(hours=0, minutes=60):
    start = (now() + timedelta(days=2, hours=hours)).replace(second=0, microsecond=0)
    return {"start_at": stamp(start), "end_at": stamp(start + timedelta(minutes=minutes))}


@pytest.mark.parametrize("definition", tools, ids=lambda t: t["name"])
def test_all_descriptions_have_sections_and_real_examples(definition):
    assert len(tools) == len(CONTRACTS) == 19
    for section in ("Purpose:", "Use When:", "Do Not Use When:", "Preconditions:", "Examples:", "Performance Hints:", "Collaboration:"):
        assert section in definition["description"]
    example = json.loads(definition["description"].split(" -> ", 1)[1].split("; ", 1)[0])
    validate_arguments(definition["name"], example)
    def check(schema, value):
        if "anyOf" in schema:
            schema = next((s for s in schema["anyOf"] if s.get("type") != "null"), schema)
        if value is None:
            return
        if schema.get("type") == "object":
            assert set(value) == set(schema["required"]) == set(schema["properties"])
            assert schema["additionalProperties"] is False
            for key, item in value.items():
                check(schema["properties"][key], item)
        if schema.get("type") == "array":
            for item in value:
                check(schema["items"], item)
    check(definition["parameters"], example)


def test_legacy_compatibility_and_strict_validation(db):
    result = execute(db, "create_task", {"title":"legacy"}, key="legacy")
    assert result["status"] == "created"
    assert execute(db, "list_tasks", {})[0]["id"] == result["id"]
    assert execute(db, "get_task", {"task_id":True})["status"] == "invalid_arguments"
    assert execute(db, "update_task", {"task_id":result["id"], "changes":{}})["status"] == "invalid_arguments"
    assert execute(db, "get_task", {"task_id":result["id"],"user_id":2})["status"] == "invalid_arguments"


def test_batch_atomicity_idempotency_and_ownership(db):
    args = {"tasks":[{"title":"a"},{"title":"b"}]}
    result = execute(db, "batch_create_tasks", args, key="batch")
    assert execute(db, "batch_create_tasks", args, key="batch")["replayed"]
    assert db.scalar(select(func.count()).select_from(Task)) == 2
    assert execute(db, "batch_create_tasks", {"tasks":[{"title":"different"}]}, key="batch")["code"] == "idempotency_conflict"
    other = seed(db, user=2)
    ids = [task["id"] for task in result["tasks"]]
    result = execute(db, "batch_update_tasks", {"updates":[
        {"task_id":ids[0],"changes":{"priority":1}}, {"task_id":other,"changes":{"priority":1}}]})
    assert result["code"] == "not_found" and db.get(Task, ids[0]).priority == 2
    result = execute(db, "batch_create_tasks", {"tasks":[{"title":"ok"},{"title":" "}]})
    assert result["status"] == "error"
    assert db.scalar(select(func.count()).select_from(Task).where(Task.user_id == 1)) == 2


def test_schedule_conflicts_duration_deadline_and_dependencies(db):
    a = seed(db, estimated_duration=60)
    b = seed(db, title="b", estimated_duration=30)
    first, second = window(), window(hours=1)
    assert execute(db, "schedule_task", {"task_id":a, **first})["status"] == "scheduled"
    assert execute(db, "schedule_task", {"task_id":b, **first})["code"] == "schedule_conflict"
    assert db.get(Task, b).scheduled_start_at is None
    assert execute(db, "schedule_task", {"task_id":b, **second})["status"] == "scheduled"
    assert execute(db, "set_task_dependency", {"task_id":b,"depends_on_id":a})["status"] == "dependency_set"
    assert execute(db, "set_task_dependency", {"task_id":a,"depends_on_id":b})["code"] == "dependency_cycle"
    assert execute(db, "complete_task", {"task_id":b,"completed":True})["code"] == "dependency_unfinished"
    assert execute(db, "reschedule_task", {"task_id":a, **window(hours=3)})["code"] == "dependency_schedule"
    assert execute(db, "update_task", {"task_id":a,"changes":{"due_at":first["start_at"]}})["code"] == "deadline_conflict"
    assert db.get(Task, a).due_at is None
    assert execute(db, "reschedule_task", {"task_id":a, **window(minutes=10)})["code"] == "duration_conflict"
    assert execute(db, "complete_task", {"task_id":a,"completed":True})["status"] == "updated"
    assert db.get(Task, a).status == "completed" and db.get(Task, a).completed_at is not None
    assert execute(db, "complete_task", {"task_id":b,"completed":True})["status"] == "updated"
    assert execute(db, "complete_task", {"task_id":a,"completed":False})["code"] == "dependency_unfinished"


@pytest.mark.parametrize("name,args", [
    ("get_task", {}), ("update_task", {"changes":{"priority":1}}),
    ("schedule_task", window()), ("reschedule_task", window()),
    ("create_reminder", {"remind_at":window()["start_at"]}), ("list_reminders", {}),
])
def test_all_targeted_operations_are_user_scoped(db, name, args):
    foreign_id = seed(db, user=2)
    assert execute(db, name, {"task_id":foreign_id, **args})["code"] == "not_found"


def test_time_validation_filters_free_slots_and_reports(db):
    task_id = seed(db, due_at=now()-timedelta(days=1))
    assert execute(db, "get_overdue_tasks", {})["total_count"] == 1
    assert execute(db, "get_task_progress", {"task_ids":[task_id]})["tasks"][0]["overdue"]
    assert execute(db, "update_task", {"task_id":task_id,"changes":{"due_at":"2030-01-01T09:00:00"}})["code"] == "invalid_time"
    assert execute(db, "update_task", {"task_id":task_id,"changes":{"clear_fields":["due_at"],"estimated_duration":60}})["status"] == "updated"
    chosen = window()
    execute(db, "schedule_task", {"task_id":task_id, **chosen})
    slots = execute(db, "get_available_slots", {**window(minutes=180),"min_duration":60})["slots"]
    assert len(slots) == 1 and slots[0]["start_at"] == chosen["end_at"]
    assert execute(db, "get_schedule", chosen)["total_count"] == 1
    report = execute(db, "generate_progress_report", {"start_at":stamp(now()-timedelta(days=1)),"end_at":stamp(now()+timedelta(days=3))})
    assert report["total_tasks"] == 1 and report["completion_rate"] == 0


def test_status_transitions_clear_and_restore_completion_timestamp(db):
    task_id = seed(db)
    execute(db, "complete_task", {"task_id":task_id,"completed":True})
    completed_at = db.get(Task, task_id).completed_at
    execute(db, "complete_task", {"task_id":task_id,"completed":True})
    assert db.get(Task, task_id).completed_at == completed_at
    result = execute(db, "update_task", {"task_id":task_id,"changes":{"status":"in_progress"}})
    assert result["tasks"][0]["status"] == "in_progress"
    assert not db.get(Task, task_id).completed and db.get(Task, task_id).completed_at is None
    execute(db, "update_task", {"task_id":task_id,"changes":{"status":"completed"}})
    assert db.get(Task, task_id).completed and db.get(Task, task_id).completed_at is not None


def test_replan_proposal_apply_stale_plan_and_partial_fit(db):
    a, b = seed(db, estimated_duration=60), seed(db, title="b", estimated_duration=60)
    execute(db, "set_task_dependency", {"task_id":b,"depends_on_id":a})
    args = {"mode":"propose","task_ids":[b,a],"available_windows":[window(minutes=180)]}
    plan = execute(db, "replan_schedule", args)
    assert plan["status"] == "proposed" and not plan["unplanned_task_ids"]
    assert [item["task_id"] for item in plan["changes"]] == [a,b]
    assert db.get(Task, a).scheduled_start_at is None
    assert tool_risk("replan_schedule", args) == "LOW"
    assert tool_risk("replan_schedule", {"mode":"apply"}) == "HIGH"
    execute(db, "update_task", {"task_id":a,"changes":{"priority":1}})
    assert execute(db, "replan_schedule", {"mode":"apply","plan_id":plan["plan_id"]})["code"] == "stale_plan"
    plan = execute(db, "replan_schedule", args)
    assert execute(db, "replan_schedule", {"mode":"apply","plan_id":plan["plan_id"]})["status"] == "applied"
    assert execute(db, "replan_schedule", {"mode":"apply","plan_id":plan["plan_id"]})["replayed"]
    short = execute(db, "replan_schedule", {**args,"available_windows":[window(minutes=30)]})
    assert len(short["unplanned_task_ids"]) == 2
    assert execute(db, "replan_schedule", {"mode":"apply","plan_id":short["plan_id"]})["code"] == "incomplete_plan"
    assert execute(db, "replan_schedule", {"mode":"apply","plan_id":plan["plan_id"]}, user=2)["code"] == "not_found"


def test_reminders_persist_retry_deliver_once_and_cascade(db):
    task_id = seed(db)
    args = {"task_id":task_id,"remind_at":window()["start_at"]}
    result = execute(db, "create_reminder", args, key="remind")
    assert result["delivery"] == "pending_worker"
    assert execute(db, "create_reminder", args, key="remind")["replayed"]
    reminder = db.get(TaskReminder, result["reminder_id"])
    assert not deliver_in_session(db, reminder.id)
    reminder.remind_at = now()-timedelta(seconds=1)
    db.commit()
    failed_queue = SimpleNamespace(enqueue=lambda *a, **k: (_ for _ in ()).throw(ConnectionError()))
    with pytest.raises(ConnectionError):
        enqueue_due(db, failed_queue)
    db.rollback()
    queued = []
    queue = SimpleNamespace(enqueue=lambda *a, **k: queued.append(a))
    assert enqueue_due(db, queue) == 1
    assert enqueue_due(db, queue) == 0
    assert deliver_in_session(db, reminder.id)
    assert not deliver_in_session(db, reminder.id)
    assert db.scalar(select(func.count()).select_from(TaskNotification)) == 1
    assert execute(db, "list_reminders", {})["reminders"][0]["status"] == "delivered"
    execute(db, "delete_task", {"task_id":task_id})
    assert db.scalar(select(func.count()).select_from(TaskNotification)) == 0


def test_harness_approval_resume_exactly_once_and_error_feedback(db, monkeypatch):
    # Contracts use a conservative byte-per-token bound; leave room for all 19 tools.
    monkeypatch.setenv("AGENT_CONTEXT_WINDOW_TOKENS", "65536")
    monkeypatch.setenv("AGENT_INPUT_BUDGET_TOKENS", "50000")
    task_id = seed(db)
    scripted_model(monkeypatch,
        reply("", call("update_task", {"task_id":task_id,"changes":{"due_at":"bad"}})),
        reply("", call("batch_update_tasks", {"updates":[{"task_id":task_id,"changes":{"priority":1}}]})),
        reply("Done"))
    result = llm.run_agent("Set task 1 priority", uuid4(), db, db.get(User, 1))
    assert result["status"] == "pending_approval", result
    assert db.get(Task, task_id).priority == 2
    decision = AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True)
    completed = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]), decision=decision)
    assert completed["status"] == "completed" and db.get(Task, task_id).priority == 1
    replay = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]), decision=decision)
    assert replay["replayed"]
    actions = db.scalars(select(AgentAction).where(AgentAction.run_id == UUID(result["run_id"]))).all()
    assert {action.status for action in actions} == {"failed","succeeded"}


def test_harness_invalid_arguments_are_returned_to_model(db, monkeypatch):
    monkeypatch.setenv("AGENT_INPUT_BUDGET_TOKENS", "30000")
    observed = scripted_model(monkeypatch, reply("", call("get_task", {"task_id":False})), reply("Corrected"))
    result = llm.run_agent("help", uuid4(), db, db.get(User, 1))
    assert result["status"] == "completed", result
    assert any("invalid_arguments" in item.get("output", "") for item in observed[-1]["input"])


def test_default_context_budget_supports_multiple_tool_steps(db, monkeypatch):
    monkeypatch.delenv("AGENT_INPUT_BUDGET_TOKENS", raising=False)
    monkeypatch.delenv("AGENT_CONTEXT_WINDOW_TOKENS", raising=False)
    task_id = seed(db)
    scripted_model(monkeypatch,
        reply("", call("get_task", {"task_id":task_id})),
        reply("", call("update_task", {"task_id":task_id,"changes":{"priority":1}})),
        reply("", call("schedule_task", {"task_id":task_id, **window()})),
        reply("Done"))
    result = llm.run_agent("Schedule task 1", uuid4(), db, db.get(User, 1))
    assert result["status"] == "completed", result
    assert db.get(Task, task_id).scheduled_start_at is not None


def test_completion_replay_does_not_override_a_later_reopen(db, monkeypatch):
    task_id = seed(db)
    scripted_model(monkeypatch, *[
        reply("", call("complete_task", {"task_id":task_id,"completed":value}))
        for value in (True,False,True)
    ], reply("Finished"))
    result = llm.run_agent("Complete task 1, reopen it, then complete it again", uuid4(), db, db.get(User, 1))
    assert result["status"] == "completed", result
    assert db.get(Task, task_id).completed


def test_plan_approval_preview_rejection_and_success(db, monkeypatch):
    task_id = seed(db, estimated_duration=60)
    proposal = execute(db, "replan_schedule", {"mode":"propose","task_ids":[task_id],"available_windows":[window()]})
    scripted_model(monkeypatch, reply("", call("replan_schedule", {"mode":"apply","plan_id":proposal["plan_id"]})))
    result = llm.run_agent("Apply plan", uuid4(), db, db.get(User, 1))
    approval = result["pending_approvals"][0]
    assert approval["preview"]["proposal"]["changes"] == proposal["changes"]
    rejected = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]),
        decision=AgentDecision(action_id=approval["action_id"], approve=False))
    assert rejected["status"] == "completed" and db.get(Task, task_id).scheduled_start_at is None
    scripted_model(monkeypatch,
        reply("", call("replan_schedule", {"mode":"apply","plan_id":proposal["plan_id"]})), reply("Applied"))
    result = llm.run_agent("Apply plan", uuid4(), db, db.get(User, 1))
    applied = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]),
        decision=AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True))
    assert applied["status"] == "completed", applied
    assert db.get(Task, task_id).scheduled_start_at is not None


def test_approval_detects_concurrent_attribute_edit(db, monkeypatch):
    task_id = seed(db)
    scripted_model(monkeypatch,
        reply("", call("batch_update_tasks", {"updates":[{"task_id":task_id,"changes":{"priority":1}}]})),
        reply("Task changed; please review"))
    result = llm.run_agent("Update task 1", uuid4(), db, db.get(User, 1))
    execute(db, "update_task", {"task_id":task_id,"changes":{"priority":3}})
    applied = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]),
        decision=AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True))
    assert db.get(Task, task_id).priority == 3
    assert applied["tool_events"][-1]["result"]["status"] == "task_changed"


def test_inbox_requires_auth_and_filters_owner(db):
    from fastapi.testclient import TestClient
    from main import app
    from ai_task_manager.database import get_db
    from ai_task_manager.auth import get_current_user
    for owner in (1,2):
        task_id = seed(db, user=owner)
        reminder = TaskReminder(user_id=owner, task_id=task_id, remind_at=now()-timedelta(seconds=1), message=f"user {owner}")
        db.add(reminder)
        db.commit()
        deliver_in_session(db, reminder.id)
    original = app.dependency_overrides.copy()
    try:
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            assert client.get("/my/notifications").status_code in (401,403)
            app.dependency_overrides[get_current_user] = lambda: db.get(User, 1)
            response = client.get("/my/notifications")
            assert response.status_code == 200
            assert [row["message"] for row in response.json()["notifications"]] == ["user 1"]
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original)
