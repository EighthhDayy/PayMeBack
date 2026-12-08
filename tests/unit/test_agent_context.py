"""Four focused context checks and one Agent/HITL integration scenario."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import httpx
import openai
from pydantic import ValidationError
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ai_task_manager import agent_context as ctx, agent_memory, agent_runtime, llm
from ai_task_manager.models import AgentConversation, AgentMessage, AgentTurn, AgentRun, AgentAction, Task, User
from ai_task_manager.schemas import AgentDecision
from tests.agent_helpers import call, reply, scripted_model
from tests.unit.test_agent_runtime import runtime_db


@pytest.fixture
def context_db(runtime_db, monkeypatch):
    # These tests isolate historical-context compression at the original small budget.
    # Full 19-tool context and Harness integration live in test_task_tools_expansion.
    monkeypatch.setattr(llm, "tools", [tool for tool in llm.tools if tool["name"] in
                                    {"create_task", "list_tasks", "complete_task", "delete_task"}])
    # Exercise the real new migration on a separate test database.
    path = Path(__file__).resolve().parents[2] / "src/ai_task_manager/alembic/versions/b5c372f91864_add_conversation_context_memory.py"
    spec = importlib.util.spec_from_file_location("context_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with runtime_db.begin() as connection:
        connection.execute(text("ALTER TABLE agent_conversations DROP COLUMN context_memory"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
    monkeypatch.setenv("AGENT_CONTEXT_WINDOW_TOKENS", "14000")
    monkeypatch.setenv("AGENT_INPUT_BUDGET_TOKENS", "11000")
    monkeypatch.setenv("AGENT_RESPONSE_RESERVE_TOKENS", "800")
    return runtime_db


DECISION = "I was considering deleting task 26, but I decided to keep it. Do not delete task 26 unless explicitly requested again."


def seed_history(engine):
    with Session(engine) as db:
        conversation = AgentConversation(owner_id=1, title="Long conversation")
        db.add(conversation)
        db.flush()
        original = []
        for index in range(6):
            turn = AgentTurn(owner_id=1, conversation_id=conversation.id, request_id=uuid4(),
                             prompt_hash="a" * 64, response={})
            db.add(turn)
            db.flush()
            for role, content in (("user", DECISION if index == 0 else f"Discuss topic {index}."),
                                  ("assistant", "Historical explanation. " * 48 + f"Topic {index}.")):
                row = AgentMessage(conversation_id=conversation.id, turn_id=turn.id, role=role,
                                   content=content, tool_events=[], status="completed" if role == "assistant" else None)
                db.add(row)
                db.flush()
                original.append({"id": row.id, "turn_id": str(turn.id), "role": role, "content": content,
                                 "status": row.status, "tool_events": []})
        run = AgentRun(request_id=uuid4(), user_id=1, conversation_id=conversation.id,
                       checkpoint={"prompt": "What should I do next?", "phase": "model"})
        db.add(run)
        db.commit()
        return conversation.id, run.run_id, original


def summary_model(monkeypatch):
    calls = []

    def parse(**kwargs):
        sources = json.loads(kwargs["input"][0]["content"])
        calls.append(sources)
        summary = {name: [] for name in ctx.HistoricalSummary.model_fields}
        assistant = next(m for m in sources if m["role"] == "assistant")
        summary["relevant_context"] = [{"source_message_id": assistant["source_message_id"],
                                        "quote": "Historical explanation.", "uncertain": False}]
        for source in sources:
            if source["content"] == DECISION:
                summary["decisions"].append({"source_message_id": source["source_message_id"],
                                              "quote": DECISION, "uncertain": False})
        return summary_reply(summary)

    monkeypatch.setattr(agent_memory, "_request_summary", parse)
    return calls


def summary_reply(value):
    return SimpleNamespace(status="completed", output=[SimpleNamespace(
        type="message", phase="final_answer", content=[SimpleNamespace(
            type="output_text", text=json.dumps(value) if value is not None else "")])])


def build(db, run):
    return agent_memory.build_agent_context(db, run, run.checkpoint, [], [], llm.AGENT_INSTRUCTIONS, llm.tools)


def test_token_budget_keeps_current_request_and_fails_if_critical_alone_is_too_large():
    turns = [[{"id": index * 2 + 1, "turn_id": str(index), "role": "user", "content": f"topic {index}"},
              {"id": index * 2 + 2, "turn_id": str(index), "role": "assistant", "content": "说明" * 80}]
             for index in range(10)]
    limits = ctx.ContextLimits(context_window=3000, input_budget=2200, response_reserve=400)
    prompt = "保留当前请求的全部内容。"
    messages, info = ctx.assemble_context(instructions="system", tools=[], prompt=prompt, tasks=[],
        critical={"approval_required": True}, segments=[], turns=turns, trace=[], limits=limits)
    assert ctx.input_tokens("system", [], messages) <= limits.input_budget
    assert messages[-1]["content"] == prompt
    assert len(info["recent_message_ids"]) % 2 == 0
    with pytest.raises(ctx.ContextBudgetError):
        ctx.assemble_context(instructions="system", tools=[], prompt=prompt, tasks=[],
            critical={"protected": "重要约束" * 1000}, segments=[], turns=[], trace=[], limits=limits)


def test_compression_preserves_recent_turns_and_safe_fallback(context_db, monkeypatch, caplog):
    _, run_id, original = seed_history(context_db)
    # An unusable summary does not replace source records or fabricate memory.
    monkeypatch.setenv("AGENT_MODEL", "configured-test-model")
    def unavailable_summary(**kwargs):
        assert kwargs["model"] == "configured-test-model"
        return summary_reply(None)
    monkeypatch.setattr(agent_memory, "_request_summary", unavailable_summary)
    with Session(context_db) as db:
        run = db.get(AgentRun, run_id)
        fallback, info, limits = build(db, run)
        assert info["fallback"] and not info["summary_ranges"]
        assert ctx.input_tokens(llm.AGENT_INSTRUCTIONS, llm.tools, fallback) <= limits.input_budget
    assert "Context compression fallback stage=parse reason=no_parsed_summary" in caplog.text
    assert DECISION not in caplog.text
    calls = summary_model(monkeypatch)
    with Session(context_db) as db:
        messages, info, limits = build(db, db.get(AgentRun, run_id))
        assert calls and info["summary_ranges"]
        assert original[-1]["content"] in [m["content"] for m in messages]
        assert original[-2]["content"] in [m["content"] for m in messages]
        covered = {m["source_message_id"] for batch in calls for m in batch}
        assert not covered.intersection(info["recent_message_ids"])
        assert ctx.input_tokens(llm.AGENT_INSTRUCTIONS, llm.tools, messages) <= limits.input_budget


def test_non_reducing_summary_is_reported_without_persisting(context_db, monkeypatch, caplog):
    _, run_id, _ = seed_history(context_db)
    def expanding_summary(**kwargs):
        sources = json.loads(kwargs["input"][0]["content"])
        summary = {name: [] for name in ctx.HistoricalSummary.model_fields}
        summary["relevant_context"] = [{"source_message_id": m["source_message_id"],
            "quote": m["content"], "uncertain": False} for m in sources for _ in range(3)]
        return summary_reply(summary)
    monkeypatch.setattr(agent_memory, "_request_summary", expanding_summary)
    with Session(context_db) as db:
        run = db.get(AgentRun, run_id)
        _, info, _ = build(db, run)
        assert info["fallback"] and not info["summary_ranges"]
        assert db.get(AgentConversation, run.conversation_id).context_memory is None
    assert "stage=reduction reason=non_reducing_summary" in caplog.text
    assert DECISION not in caplog.text


def test_sdk_parse_failure_is_classified_before_accepting_only_complete_json(context_db, monkeypatch, caplog):
    from ai_task_manager.ai_budget import BudgetedClient
    conversation_id, run_id, original = seed_history(context_db)
    mode = "incomplete"

    def transport(request):
        body = json.loads(request.content)
        assert body["text"]["format"]["strict"] is True
        assert body["text"]["format"]["schema"] == ctx.HistoricalSummary.model_json_schema()
        summary = {name: [] for name in ctx.HistoricalSummary.model_fields}
        summary["relevant_context"] = [{"source_message_id": original[1]["id"],
                                       "quote": "Historical explanation.", "uncertain": False}]
        text_out = '{"goals":[' if mode == "incomplete" else json.dumps(summary)
        if mode == "missing_field":
            del summary["constraints"]
            text_out = json.dumps(summary)
        output = [{"type": "message", "id": "msg_final", "role": "assistant", "phase": "final_answer",
                   "status": "incomplete" if mode == "incomplete" else "completed",
                   "content": [{"type": "output_text", "text": text_out, "annotations": []}]}]
        if mode == "valid":
            output.insert(0, {"type": "message", "id": "msg_note", "role": "assistant", "phase": "commentary",
                              "status": "completed", "content": [{"type": "output_text",
                              "text": "private non-JSON commentary", "annotations": []}]})
        return httpx.Response(200, json={"id": "resp_summary", "created_at": 0, "object": "response", "model": "test",
            "status": "incomplete" if mode == "incomplete" else "completed", "output": output,
            "incomplete_details": {"reason": "max_output_tokens"} if mode == "incomplete" else None})

    with openai.OpenAI(api_key="test-key", max_retries=0,
                       http_client=httpx.Client(transport=httpx.MockTransport(transport))) as sdk:
        # This is the original failure mechanism: HTTP 200, but SDK auto-parsing
        # raises inside responses.parse() before the caller can inspect completion.
        with pytest.raises(ValidationError) as error:
            sdk.responses.parse(model="test", input="synthetic", text_format=ctx.HistoricalSummary)
        assert error.value.errors(include_input=False)[0]["type"] == "json_invalid"
        monkeypatch.setattr(llm, "client", BudgetedClient(sdk))
        with Session(context_db) as db:
            run = db.get(AgentRun, run_id)
            _, info, _ = build(db, run)
            assert info["fallback"] and db.get(AgentConversation, conversation_id).context_memory is None
            assert "stage=response reason=max_output_tokens" in caplog.text
            mode = "missing_field"
            _, info, _ = build(db, run)
            assert info["fallback"] and db.get(AgentConversation, conversation_id).context_memory is None
            assert "stage=parse reason=invalid_structured_output" in caplog.text
            assert "'type': 'missing', 'loc': ['constraints']" in caplog.text
            mode = "valid"
            _, info, _ = build(db, run)
            assert info["summary_ranges"]
            db.commit()
        context_db.dispose()
        with Session(context_db) as db:
            assert db.get(AgentConversation, conversation_id).context_memory["segments"]
            assert db.scalars(select(AgentMessage.content).order_by(AgentMessage.id)).all() == [m["content"] for m in original]
    assert "private non-JSON commentary" not in caplog.text and DECISION not in caplog.text


def test_critical_constraints_task_ids_and_pending_approvals_are_authoritative(context_db, monkeypatch):
    conversation_id, run_id, original = seed_history(context_db)
    summary_model(monkeypatch)
    with Session(context_db) as db:
        paused = AgentRun(request_id=uuid4(), user_id=1, conversation_id=conversation_id,
                          status="pending_approval", checkpoint={"prompt": "删除任务26", "phase": "tools"})
        db.add(paused)
        db.flush()
        action = AgentAction(run_id=paused.run_id, tool_call_id="delete_26", tool_name="delete_task",
                             arguments={"task_id": 26}, status="pending_approval")
        db.add(action)
        db.commit()
        messages, _, _ = build(db, db.get(AgentRun, run_id))
        serialized = json.dumps(messages, ensure_ascii=False)
        assert DECISION in serialized and '"task_id": 26' in serialized.replace('\\"', '"')
        assert "pending_approval" in serialized and "approval_decision" in serialized
        assert action.status == "pending_approval" and action.approval_decision is None
    invalid = {name: [] for name in ctx.HistoricalSummary.model_fields}
    invalid["decisions"] = [{"source_message_id": original[0]["id"], "quote": "Delete task 99", "uncertain": False}]
    with pytest.raises(ValueError):
        ctx.validate_summary(invalid, original)
    invalid["decisions"] = []
    invalid["completed_work"] = [{"source_message_id": original[0]["id"], "quote": DECISION, "uncertain": False}]
    with pytest.raises(ValueError):
        ctx.validate_summary(invalid, original)  # User discussion is not a committed operation.


def test_persistent_memory_reuse_and_user_isolation_keep_originals_intact(context_db, monkeypatch):
    conversation_id, run_id, original = seed_history(context_db)
    calls = summary_model(monkeypatch)
    with Session(context_db) as db:
        _, info, _ = build(db, db.get(AgentRun, run_id))
        ranges = info["summary_ranges"]
        db.commit()
    assert ranges
    before = len(calls)
    context_db.dispose()
    with Session(context_db) as db:
        run = db.get(AgentRun, run_id)
        _, info, _ = build(db, run)
        assert info["summary_ranges"] == ranges and len(calls) == before
        assert db.get(AgentConversation, conversation_id).context_memory["segments"]
        assert db.scalars(select(AgentMessage.content).order_by(AgentMessage.id)).all() == [m["content"] for m in original]
        foreign = SimpleNamespace(user_id=2, conversation_id=conversation_id, run_id=run_id,
                                  request_id=run.request_id, checkpoint=run.checkpoint)
        with pytest.raises(HTTPException) as error:
            build(db, foreign)
        assert error.value.status_code == 404


def test_actual_agent_uses_compressed_context_and_preserves_hitl_after_reload(context_db, monkeypatch):
    conversation_id, old_run_id, original = seed_history(context_db)
    with Session(context_db) as db:
        db.get(AgentRun, old_run_id).status = "completed"
        db.add(Task(id=26, title="保留的任务", user_id=1))
        db.commit()
    calls = summary_model(monkeypatch)
    observed = scripted_model(monkeypatch, reply("", call("delete_task", {"task_id": 26}, "delete_26"),
                                               call("create_task", {"title": "后续任务"}, "create_after")), reply("完成"))
    with Session(context_db) as db:
        result = agent_memory.run_turn("现在明确请求删除任务26。", uuid4(), conversation_id, db, db.get(User, 1))
        assert result["status"] == "pending_approval" and db.get(Task, 26) is not None
        assert calls and result["context_info"]["summary_ranges"]
    context_db.dispose()
    decision = AgentDecision(action_id=result["pending_approvals"][0]["action_id"], approve=True)
    with Session(context_db) as db:
        final = agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]), decision=decision)
        assert final["status"] == "completed"
        assert db.get(Task, 26) is None
        assert db.scalar(select(func.count()).select_from(Task)) == 1
        assert agent_runtime.continue_run(db, db.get(User, 1), UUID(result["run_id"]), decision=decision)["replayed"]
        assert db.scalars(select(AgentMessage.content).where(AgentMessage.id <= original[-1]["id"])
                          .order_by(AgentMessage.id)).all() == [m["content"] for m in original]
    for kwargs in observed:
        assert "previous_response_id" not in kwargs
        assert ctx.input_tokens(kwargs["instructions"], kwargs["tools"], kwargs["input"]) <= 11000
        assert kwargs["max_output_tokens"] == 800
    trace = [m for m in observed[-1]["input"] if m.get("type") in {"function_call", "function_call_output"}]
    assert {m["call_id"] for m in trace if m["type"] == "function_call"} == {"delete_26", "create_after"}
    assert {m["call_id"] for m in trace if m["type"] == "function_call_output"} == {"delete_26", "create_after"}
