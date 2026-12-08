"""Five focused checks plus one Agent protocol/approval integration scenario."""
from copy import deepcopy
import json
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_task_manager import agent_context as ctx, agent_memory, agent_runtime, llm
from ai_task_manager.models import AgentConversation, AgentMessage, AgentTurn, AgentRun, AgentAction, Task, User
from ai_task_manager.schemas import AgentDecision
from tests.agent_helpers import call, reply, scripted_model
from tests.unit.test_agent_context import context_db, seed_history, DECISION
from tests.unit.test_agent_runtime import runtime_db


def task_rows():
    return [{"id": i, "title": f"Task {i}", "completed": i % 3 == 0,
             "description": "Detailed task information. " * 40} for i in range(1, 201)]


def archived_history(engine):
    conversation_id, run_id, original = seed_history(engine)
    old_detail = "The calendar colors are blue and amber. This is a historical design choice."
    original[1]["content"] = old_detail
    summary = {name: [] for name in ctx.HistoricalSummary.model_fields}
    summary["decisions"] = [{"source_message_id": original[0]["id"], "quote": DECISION, "uncertain": False}]
    summary["relevant_context"] = [{"source_message_id": original[1]["id"], "quote": "The calendar colors are blue", "uncertain": False}]
    segment = {"from_id": original[0]["id"], "through_id": original[-3]["id"],
               "source_message_ids": [m["id"] for m in original[:-2]], "summary": summary,
               "pins": [{"source_message_id": original[0]["id"], "quote": DECISION}]}
    with Session(engine) as db:
        db.get(AgentMessage, original[1]["id"]).content = old_detail
        db.get(AgentConversation, conversation_id).context_memory = {"version": 1, "segments": [segment]}
        db.commit()
    return conversation_id, run_id, original


def test_large_tool_projection_reduces_tokens_and_keeps_exact_referenced_records():
    rows = task_rows()
    original = deepcopy(rows)
    view, stats = ctx.compact_tool_result("list_tasks", rows, prompt="show task 199", max_tokens=2048)
    assert stats["after"] < stats["before"]
    assert next(row for row in view["tasks"] if row["id"] == 199) == rows[198]
    for row in view["tasks"]:
        assert all(original[row["id"] - 1][key] == value for key, value in row.items())
    assert view["counts"]["completed"] == sum(row["completed"] for row in rows)
    assert rows == original
    small = rows[:1]
    assert ctx.compact_tool_result("list_tasks", small, max_tokens=2048)[0] is small


def test_incomplete_results_errors_and_tool_protocol_remain_honest():
    rows = task_rows()
    view, _ = ctx.compact_tool_result("list_tasks", rows, max_tokens=1024)
    assert view["incomplete"] and view["omitted_count"] > 0
    assert view["returned_count"] + view["omitted_count"] == len(rows)
    assert "description" in view["fields_omitted_on_unreferenced_rows"]
    error = {"status": "error", "code": "database_error", "detail": "x" * 5000}
    assert ctx.compact_tool_result("list_tasks", error, max_tokens=100)[0] is error
    failed_row = [{**rows[0], "status": "failed", "error": "read_failed"}]
    assert ctx.compact_tool_result("list_tasks", failed_row, max_tokens=100)[0] is failed_row
    trace = [{"type": "function_call", "name": "list_tasks", "call_id": "list_1", "arguments": "{}"},
             {"type": "function_call_output", "call_id": "list_1", "output": json.dumps(rows)}]
    original = deepcopy(trace)
    projected, _ = ctx.compact_tool_trace(trace, "", ctx.ContextLimits())
    assert projected[0] == trace[0] and projected[1]["call_id"] == "list_1"
    assert json.loads(projected[1]["output"])["incomplete"] and trace == original


def test_recall_prefers_summaries_and_can_restore_original_source(context_db):
    conversation_id, _, original = archived_history(context_db)
    with Session(context_db) as db:
        records = agent_memory.retrieve_history(db, 1, conversation_id, "task 26 decision")
        decision = next(item for item in records if item["source_message_id"] == original[0]["id"])
        assert decision["source_kind"] == "summary" and decision["quote"] == DECISION
        summary = agent_memory.retrieve_history(db, 1, conversation_id, "calendar")
        assert summary[0]["source_kind"] == "summary" and summary[0]["quote"] == "The calendar colors are blue"
        exact = agent_memory.retrieve_history(db, 1, conversation_id, "calendar 完整原文")
        assert exact[0]["source_message_id"] == original[1]["id"]
        assert exact[0]["source_kind"] == "message" and exact[0]["quote"] == original[1]["content"]
        assert db.scalars(select(AgentMessage.content).order_by(AgentMessage.id)).all() == [m["content"] for m in original]


def test_history_and_detail_reads_are_owned_even_for_explicit_foreign_ids(context_db):
    conversation_id, _, _ = archived_history(context_db)
    with Session(context_db) as db:
        other = AgentConversation(owner_id=2, title="Private")
        db.add(other)
        db.flush()
        turn = AgentTurn(owner_id=2, conversation_id=other.id, request_id=uuid4(), prompt_hash="b" * 64, response={})
        db.add(turn)
        db.flush()
        message = AgentMessage(conversation_id=other.id, turn_id=turn.id, role="user", content="private calendar", tool_events=[])
        foreign_task = Task(title="Private task", user_id=2)
        db.add_all([message, foreign_task])
        db.commit()
        with pytest.raises(HTTPException) as error:
            agent_memory.retrieve_history(db, 1, other.id, "calendar")
        assert error.value.status_code == 404
        own = agent_memory.retrieve_history(db, 1, conversation_id, f"source {message.id} calendar 完整原文")
        assert all(item["source_message_id"] != message.id for item in own)
        assert "private calendar" not in json.dumps(own)
        assert llm.list_tasks_tool(db.get(User, 1), db, task_ids=[foreign_task.id]) == []
        # Even a malformed source reference in this user's cache cannot cross ownership.
        memory = deepcopy(db.get(AgentConversation, conversation_id).context_memory)
        memory["segments"][0]["summary"]["relevant_context"].append(
            {"source_message_id": message.id, "quote": "private calendar", "uncertain": False})
        db.get(AgentConversation, conversation_id).context_memory = memory
        db.flush()
        assert all(item["source_message_id"] != message.id for item in agent_memory.retrieve_history(db, 1, conversation_id, "private calendar"))


def test_retrieval_and_compressed_outputs_fit_budget_without_duplicate_or_lost_critical_state(context_db, monkeypatch):
    _, run_id, original = archived_history(context_db)
    monkeypatch.setattr(agent_memory, "_request_summary", lambda **kwargs: pytest.fail("Existing memory should be reused"))
    rows = task_rows()
    trace = [{"type": "function_call", "name": "list_tasks", "call_id": "list_1", "arguments": "{}"},
             {"type": "function_call_output", "call_id": "list_1", "output": json.dumps(rows)}]
    raw = deepcopy(trace)
    limits = ctx.ContextLimits.from_env()
    projected, stats = ctx.compact_tool_trace(trace, "task 26 calendar 完整原文", limits)
    with Session(context_db) as db:
        run = db.get(AgentRun, run_id)
        state = {**run.checkpoint, "prompt": "task 26 calendar 完整原文"}
        messages, info, _ = agent_memory.build_agent_context(db, run, state, rows, projected, llm.AGENT_INSTRUCTIONS, llm.tools)
        assert ctx.input_tokens(llm.AGENT_INSTRUCTIONS, llm.tools, messages + projected) <= limits.input_budget
        assert info["historical_records_included"] >= 1 and info["historical_records_retrieved"] >= info["historical_records_included"]
        text = json.dumps(messages, ensure_ascii=False)
        assert text.count(original[1]["content"]) == 1 and DECISION in text
        assert info["tool_tokens_after"] < info["tool_tokens_before"] and stats["after"] < stats["before"]
    assert trace == raw


def test_agent_keeps_authoritative_results_and_resumes_approved_operation_once(context_db, monkeypatch):
    conversation_id, old_run_id, original = archived_history(context_db)
    monkeypatch.setenv("AGENT_INPUT_BUDGET_TOKENS", "20000")
    monkeypatch.setenv("AGENT_CONTEXT_WINDOW_TOKENS", "24000")
    rows = task_rows()
    with Session(context_db) as db:
        db.get(AgentRun, old_run_id).status = "completed"
        db.add_all(Task(**row, user_id=1) for row in rows)
        db.commit()
    monkeypatch.setattr(agent_memory, "_request_summary", lambda **kwargs: pytest.fail("No new summary is needed"))
    observed = scripted_model(monkeypatch,
        reply("", call("list_tasks", {}, "list_all")),
        reply("", call("list_tasks", {"task_ids": [199], "offset": None, "limit": None, "completed": None}, "details")),
        reply("", call("delete_task", {"task_id": 199}, "delete_199")), reply("已删除任务199"))
    with Session(context_db) as db:
        result = agent_memory.run_turn("先核对任务199的完整详情，再删除任务199。", uuid4(), conversation_id, db, db.get(User, 1))
        assert result["status"] == "pending_approval" and db.get(Task, 199) is not None
        read = db.scalar(select(AgentAction).where(AgentAction.tool_call_id == "list_all"))
        assert read.result == rows  # Full original descriptions and all 200 records survive.
    context_db.dispose()
    decision = AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True)
    with Session(context_db) as db:
        approved = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]), decision=decision)
        assert approved["status"] == "completed" and db.get(Task, 199) is None
        assert agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]), decision=decision)["replayed"]
        checkpoint = db.get(AgentRun, UUID(result["run_id"])).checkpoint
        raw_outputs = [m for m in checkpoint["model_trace"] + checkpoint["outputs"] if m.get("type") == "function_call_output"]
        assert json.loads(next(m for m in raw_outputs if m["call_id"] == "list_all")["output"]) == rows
        assert db.scalars(select(AgentMessage.content).where(AgentMessage.id <= original[-1]["id"])
                          .order_by(AgentMessage.id)).all() == [m["content"] for m in original]
    assert len(observed) == 4
    list_view = next(m for m in observed[1]["input"] if m.get("type") == "function_call_output" and m["call_id"] == "list_all")
    assert json.loads(list_view["output"])["incomplete"]
    detail_view = next(m for m in observed[2]["input"] if m.get("type") == "function_call_output" and m["call_id"] == "details")
    assert json.loads(detail_view["output"]) == [rows[198]]
    for kwargs in observed:
        assert ctx.input_tokens(kwargs["instructions"], kwargs["tools"], kwargs["input"]) <= 20000
