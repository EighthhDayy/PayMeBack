"""Durable checkpoints and ownership for the existing tool-calling loop."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text

from ai_task_manager.models import AgentAction, AgentMessage, AgentRun, AgentTurn


from ai_task_manager.task_tool_contracts import TOOL_RISK, tool_risk
TERMINAL = {"completed", "failed"}


@contextmanager
def execution_lock(db, user_id):
    """Keep the existing per-user exclusion across checkpoint commits.

    A dedicated, pinned PostgreSQL connection owns a session advisory lock.
    A dead worker drops the connection and releases the lock automatically.
    """
    if db.get_bind().dialect.name != "postgresql":
        yield  # SQLite is used only by isolated tests, never deployment.
        return
    with db.get_bind().connect() as connection:
        acquired = connection.scalar(text("SELECT pg_try_advisory_lock(1280331079, :user_id)"),
                                     {"user_id": user_id})
        connection.commit()
        if not acquired:
            raise HTTPException(409, "Agent request is still running")
        try:
            yield
        finally:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(1280331079, :user_id)"),
                                   {"user_id": user_id})
                connection.commit()
            except Exception:
                connection.invalidate()  # Never return a locked connection to the pool.


def owned_run(db, user_id, run_id, *, lock=False):
    query = select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.user_id == user_id)
    if lock:
        query = query.with_for_update()
    run = db.scalar(query.execution_options(populate_existing=True))
    if run is None:
        raise HTTPException(404, "Agent run not found")
    return run


def actions(db, run):
    return db.scalars(select(AgentAction).where(AgentAction.run_id == run.run_id)
                      .order_by(AgentAction.action_id)).all()


def run_response(db, run):
    state = run.checkpoint
    pending = [{"action_id": str(action.action_id), "tool_name": action.tool_name,
                "arguments": action.arguments, "risk": tool_risk(action.tool_name, action.arguments),
                "preview": action.result}
               for action in actions(db, run) if action.status == "pending_approval"]
    return {**({"context_info": state["context_info"]} if "context_info" in state else {}),
            "run_id": str(run.run_id), "request_id": str(run.request_id),
            "conversation_id": str(run.conversation_id) if run.conversation_id else None,
            "answer": state.get("answer", "本轮执行尚未完成，可查看状态并恢复。"),
            "status": run.status, "current_step": run.current_step,
            "tool_events": state.get("tool_events", []),
            "successful_actions": state.get("successful_actions", []),
            "pending_approvals": pending, "last_error": run.last_error, "replayed": False}


def save(db, run, state, *, status=None, error=None):
    # JSON mutations must replace the value so SQLAlchemy tracks them.
    run.checkpoint = deepcopy(state)
    run.updated_at = datetime.now(timezone.utc)
    if status:
        run.status = status
    run.last_error = error
    db.flush()
    response = run_response(db, run)
    turn = db.scalar(select(AgentTurn).where(AgentTurn.owner_id == run.user_id,
                                           AgentTurn.request_id == run.request_id))
    if turn is not None:
        turn.response = response
        message = db.scalar(select(AgentMessage).where(AgentMessage.turn_id == turn.id,
                                                      AgentMessage.role == "assistant"))
        if message is not None:
            message.content = response["answer"]
            message.tool_events = response["tool_events"]
            message.status = response["status"]
    # The caller's task mutation, action result, checkpoint and transcript commit together.
    db.commit()
    return response


def get_run(db, user_id, run_id):
    run = owned_run(db, user_id, run_id)
    return {**run_response(db, run), "actions": [
        {"action_id": str(a.action_id), "tool_call_id": a.tool_call_id,
         "tool_name": a.tool_name, "arguments": a.arguments,
         "status": a.status, "result": a.result} for a in actions(db, run)]}


def continue_run(db, user, run_id, *, decision=None):
    from ai_task_manager.llm import run_agent

    user_id = user.id
    with execution_lock(db, user_id):
        run = owned_run(db, user_id, run_id, lock=True)
        state = deepcopy(run.checkpoint)
        if decision is not None:
            action = db.scalar(select(AgentAction).where(
                AgentAction.run_id == run.run_id, AgentAction.action_id == decision.action_id,
            ).with_for_update().execution_options(populate_existing=True))
            if action is None:
                raise HTTPException(404, "Agent action not found")
            if action.approval_decision is not None:
                if action.approval_decision != decision.approve:
                    raise HTTPException(409, "Approval decision already recorded")
                return {**run_response(db, run), "replayed": True}
            if run.status != "pending_approval" or action.status != "pending_approval":
                raise HTTPException(409, "Action is not awaiting approval")
            action.approval_decision = decision.approve
            action.status = "approved" if decision.approve else "rejected"
            if not decision.approve:
                action.result = {"status": "denied", "code": "user_rejected"}
                state["tool_events"].append({"name": action.tool_name, "arguments": action.arguments,
                                             "result": action.result, "status": "error"})
                state["answer"] = "已拒绝该操作。本轮停止，剩余操作未执行；此前已完成的操作保留。"
                state["phase"] = "done"
                return save(db, run, state, status="completed")
            save(db, run, state, status="running")
        else:
            if run.status == "pending_approval" or run.status in TERMINAL:
                return run_response(db, run)
            if run.last_error and run.last_error["category"] == "non_retryable":
                raise HTTPException(409, "This run cannot be safely resumed")
            if state.get("recovery_attempts", 0) >= 2:
                raise HTTPException(409, "Recovery attempt limit reached")
            # Acquiring the session lock proves no live worker still owns this run.
            state["recovery_attempts"] = state.get("recovery_attempts", 0) + 1
            if run.status == "running":
                save(db, run, state, status="interrupted",
                     error={"category": "uncertain_outcome", "code": "worker_interrupted"})
            save(db, run, state, status="running")
        return run_agent(state["prompt"], run.request_id, db, user, run=run)
