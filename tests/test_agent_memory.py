import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import openai
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ai_task_manager import llm
from ai_task_manager.agent_context import bounded_history, MAX_HISTORY_CHARACTERS, MAX_HISTORY_MESSAGES
from ai_task_manager.models import AgentConversation, AgentMessage, AgentTurn, Task, User
from tests.agent_helpers import call, post_turn, reply, scripted_model, task_snapshot
from tests.conftest import test_engine as db_engine
from tests.helpers import register_and_login
from ai_task_manager.routers import qa
from ai_task_manager.schemas import TransformerAnswer


def history(client, headers, conversation_id, **params):
    return client.get(f"/ai/agent/conversations/{conversation_id}/messages", headers=headers, params=params)


def test_three_turn_meal_tv_flow_and_refresh_restore(client, auth_headers, monkeypatch):
    observed = scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "吃饭", "description": None}),
              call("create_task", {"title": "看电视", "description": "吃完饭以后"})),
        reply("已创建吃饭和看电视两个任务。"),
    )
    first = post_turn(client, auth_headers, "我一会要去吃饭，吃完饭看电视，帮我创建任务。")
    assert first.status_code == 200, first.text
    conversation_id = first.json()["conversation_id"]
    tasks = client.get("/my/tasks", headers=auth_headers).json()
    meal = next(task for task in tasks if task["title"] == "吃饭")

    def complete(kwargs):
        assert any("吃完饭看电视" in item["content"] for item in kwargs["input"])
        assert {task["title"] for task in task_snapshot(kwargs["input"])} == {"吃饭", "看电视"}
        return reply("", call("complete_task", {"task_id": meal["id"], "completed": True}))

    scripted_model(monkeypatch, complete, reply("已将吃饭标记为完成。"))
    second = post_turn(client, auth_headers, "我吃完饭了。", conversation_id)
    assert second.status_code == 200, second.text
    assert [event["name"] for event in second.json()["tool_events"]] == ["list_tasks", "complete_task"]

    def next_task(kwargs):
        snapshot = task_snapshot(kwargs["input"])
        assert [task["title"] for task in snapshot if not task["completed"]] == ["看电视"]
        assert any(item["role"] == "assistant" and "吃饭标记为完成" in item["content"] for item in kwargs["input"])
        return reply("接下来是看电视。")

    scripted_model(monkeypatch, next_task)
    third = post_turn(client, auth_headers, "那我接下来要做什么？", conversation_id)
    assert third.status_code == 200, third.text
    assert third.json()["answer"] == "接下来是看电视。"
    page = history(client, auth_headers, conversation_id).json()
    assert [message["role"] for message in page["messages"]] == ["user", "assistant"] * 3
    assert len({message["id"] for message in page["messages"]}) == 6
    assert page["messages"][3]["tool_events"] == second.json()["tool_events"]
    assert page["messages"][-1]["content"] == third.json()["answer"]
    assert page["has_more"] is False
    listing = client.get("/ai/agent/conversations", headers=auth_headers).json()
    assert listing[0]["id"] == conversation_id
    receipt = client.get(f"/ai/agent/requests/{first.json()['request_id']}", headers=auth_headers).json()
    assert receipt["conversation_id"] == conversation_id
    assert len(observed) == 2


def test_conversations_and_receipts_are_owned(client, auth_headers, monkeypatch):
    bob = register_and_login(client, "memory_bob", "memory-b@example.com", "password123")
    scripted_model(monkeypatch, reply("甲的私人回复"))
    first = post_turn(client, auth_headers, "甲的私人消息").json()
    assert client.get("/ai/agent/conversations", headers=bob).json() == []
    assert history(client, bob, first["conversation_id"]).status_code == 404
    assert post_turn(client, bob, "继续", first["conversation_id"]).status_code == 404
    assert client.get(f"/ai/agent/requests/{first['request_id']}", headers=bob).status_code == 404
    assert history(client, auth_headers, str(uuid4())).status_code == 404


def test_context_never_loads_another_conversation(client, auth_headers, monkeypatch):
    observed = scripted_model(monkeypatch, reply("alpha reply"), reply("beta reply"))
    first = post_turn(client, auth_headers, "alpha-private-message").json()
    second = post_turn(client, auth_headers, "beta-private-message").json()
    assert first["conversation_id"] != second["conversation_id"]
    assert "alpha-private-message" not in json.dumps(observed[1]["input"])


def test_retry_replays_without_new_model_calls_messages_or_tasks(client, auth_headers, monkeypatch):
    observed = scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "吃饭", "description": "保留描述"})),
        reply("已创建"),
    )
    request_id = str(uuid4())
    first = post_turn(client, auth_headers, "创建吃饭", request_id=request_id)
    retry = post_turn(client, auth_headers, "创建吃饭", request_id=request_id)
    assert first.status_code == retry.status_code == 200
    assert retry.json() == {**first.json(), "replayed": True}
    assert len(observed) == 2
    assert len(client.get("/my/tasks", headers=auth_headers).json()) == 1
    assert len(history(client, auth_headers, first.json()["conversation_id"]).json()["messages"]) == 2
    assert post_turn(client, auth_headers, "改成其他请求", request_id=request_id).status_code == 409


@pytest.mark.parametrize("titles", [
    ("吃饭", "吃饭"), ("和张三吃饭", "和李四吃饭"),
])
def test_ambiguous_task_is_not_completed(client, auth_headers, monkeypatch, titles):
    tasks = [client.post("/my/tasks", headers=auth_headers, json={"title": title}).json() for title in titles]
    scripted_model(monkeypatch, reply("", call("complete_task", {"task_id": tasks[0]["id"], "completed": True})))
    result = post_turn(client, auth_headers, "我吃完饭了").json()
    assert "多个可能匹配" in result["answer"]
    assert result["tool_events"][-1]["result"]["status"] == "ambiguous_task"
    assert all(not task["completed"] for task in client.get("/my/tasks", headers=auth_headers).json())


def test_explicit_current_task_number_disambiguates(client, auth_headers, monkeypatch):
    tasks = [client.post("/my/tasks", headers=auth_headers, json={"title": "吃饭"}).json() for _ in range(2)]
    scripted_model(monkeypatch,
        reply("", call("complete_task", {"task_id": tasks[0]["id"], "completed": True})),
        reply("已完成指定任务"),
    )
    assert post_turn(client, auth_headers, f"完成任务 #{tasks[0]['id']}").json()["status"] == "completed"
    assert [task["completed"] for task in client.get("/my/tasks", headers=auth_headers).json()] == [True, False]


def test_transcript_save_failure_rolls_back_tasks_and_can_retry(client, auth_headers, monkeypatch):
    original_commit = Session.commit

    def fail_transcript_commit(session):
        if any(isinstance(item, AgentMessage) for item in session.new):
            raise SQLAlchemyError("simulated transcript persistence failure")
        return original_commit(session)

    def create_response():
        return reply("", call("create_task", {"title": "吃饭", "description": None}))

    scripted_model(monkeypatch, create_response(), reply("已创建"), create_response(), reply("已创建"))
    request_id = str(uuid4())
    with monkeypatch.context() as scoped:
        scoped.setattr(Session, "commit", fail_transcript_commit)
        failed = post_turn(client, auth_headers, "创建吃饭", request_id=request_id)
    assert failed.status_code == 503
    assert client.get("/my/tasks", headers=auth_headers).json() == []
    assert client.get("/ai/agent/conversations", headers=auth_headers).json() == []
    assert client.get(f"/ai/agent/requests/{request_id}", headers=auth_headers).status_code == 404
    retried = post_turn(client, auth_headers, "创建吃饭", request_id=request_id)
    assert retried.status_code == 200, retried.text
    assert len(client.get("/my/tasks", headers=auth_headers).json()) == 1


def test_partial_tool_failure_is_persisted_and_not_reexecuted(client, auth_headers, monkeypatch):
    original = llm.create_task_tool
    count = 0

    def create(**kwargs):
        nonlocal count
        count += 1
        if count == 2:
            raise SQLAlchemyError("simulated second-tool failure")
        return original(**kwargs)

    monkeypatch.setattr(llm, "create_task_tool", create)
    scripted_model(monkeypatch, reply("",
        call("create_task", {"title": "吃饭", "description": None}),
        call("create_task", {"title": "看电视", "description": None}),
    ))
    request_id = str(uuid4())
    result = post_turn(client, auth_headers, "创建吃饭和看电视", request_id=request_id)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "partial_failure"
    assert [event["status"] for event in result.json()["tool_events"]] == ["success", "success", "error"]
    assert [task["title"] for task in client.get("/my/tasks", headers=auth_headers).json()] == ["吃饭"]
    assert post_turn(client, auth_headers, "创建吃饭和看电视", request_id=request_id).json()["replayed"] is True
    assert count == 2


def test_provider_failure_after_write_preserves_truthful_receipt(client, auth_headers, monkeypatch):
    scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "吃饭", "description": None})),
        openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
    )
    request_id = str(uuid4())
    result = post_turn(client, auth_headers, "创建吃饭", request_id=request_id).json()
    assert result["status"] == "partial_failure"
    assert result["tool_events"][-1]["result"]["title"] == "吃饭"
    assert len(client.get("/my/tasks", headers=auth_headers).json()) == 1
    assert post_turn(client, auth_headers, "创建吃饭", request_id=request_id).json()["replayed"] is True


def test_concurrent_same_request_is_serialized_across_sessions(client, auth_headers, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def pause(kwargs):
        entered.set()
        assert release.wait(10)
        return reply("", call("create_task", {"title": "吃饭", "description": None}))

    observed = scripted_model(monkeypatch, pause, reply("已创建"))
    request_id = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(post_turn, client, auth_headers, "创建吃饭", None, request_id)
        try:
            assert entered.wait(10)
            second = post_turn(client, auth_headers, "创建吃饭", request_id=request_id)
            assert second.status_code == 409
        finally:
            release.set()
        assert first.result(timeout=10).status_code == 200
    assert post_turn(client, auth_headers, "创建吃饭", request_id=request_id).json()["replayed"] is True
    assert len(observed) == 2
    with Session(db_engine) as db:
        assert db.scalar(select(func.count()).select_from(Task)) == 1
        assert db.scalar(select(func.count()).select_from(AgentTurn)) == 1
        assert db.scalar(select(func.count()).select_from(AgentMessage)) == 2


def test_long_history_is_bounded_and_history_api_is_paginated(client, auth_headers, monkeypatch):
    observed = scripted_model(monkeypatch, *(reply(f"reply-{index}") for index in range(14)))
    conversation_id = None
    for index in range(14):
        result = post_turn(client, auth_headers, f"history-marker-{index}", conversation_id)
        assert result.status_code == 200, result.text
        conversation_id = result.json()["conversation_id"]
    model_input = observed[-1]["input"]
    assert len(model_input) <= MAX_HISTORY_MESSAGES + 2
    assert "history-marker-0" not in json.dumps(model_input)
    assert "history-marker-12" in json.dumps(model_input)
    page = history(client, auth_headers, conversation_id, limit=4).json()
    assert len(page["messages"]) == 4 and page["has_more"]
    older = history(client, auth_headers, conversation_id, before_id=page["next_before_id"], limit=100).json()
    assert len(older["messages"]) == 24
    ids = [row["id"] for row in older["messages"] + page["messages"]]
    assert ids == sorted(set(ids))


def test_context_character_budget_and_secret_redaction(client, auth_headers, monkeypatch):
    history_messages = [{"role": role, "content": "长" * 6000} for _ in range(20) for role in ("user", "assistant")]
    bounded = bounded_history(history_messages)
    assert sum(len(row["content"]) for row in bounded) <= MAX_HISTORY_CHARACTERS
    assert len(bounded) <= MAX_HISTORY_MESSAGES
    observed = scripted_model(monkeypatch, reply("收到。"))
    result = post_turn(client, auth_headers, "password: private-value 密码：另一个密码 Bearer private-token")
    assert result.status_code == 200
    model_input = json.dumps(observed[0]["input"], ensure_ascii=False)
    assert "private-value" not in model_input and "另一个密码" not in model_input and "private-token" not in model_input
    with Session(db_engine) as db:
        messages = db.scalars(select(AgentMessage)).all()
        assert all("private-value" not in message.content for message in messages)
        assert db.scalar(select(func.count()).select_from(AgentConversation)) == 1


def test_lost_commit_acknowledgement_is_recovered_by_receipt(client, auth_headers, monkeypatch):
    original_commit = Session.commit

    def committed_but_reply_lost(session):
        has_transcript = any(isinstance(item, AgentMessage) for item in session.new)
        original_commit(session)
        if has_transcript:
            raise SQLAlchemyError("simulated lost commit acknowledgement")

    observed = scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "吃饭", "description": None})),
        reply("已创建"),
    )
    request_id = str(uuid4())
    with monkeypatch.context() as scoped:
        scoped.setattr(Session, "commit", committed_but_reply_lost)
        assert post_turn(client, auth_headers, "创建吃饭", request_id=request_id).status_code == 503
    receipt = client.get(f"/ai/agent/requests/{request_id}", headers=auth_headers)
    assert receipt.status_code == 200 and receipt.json()["replayed"]
    assert post_turn(client, auth_headers, "创建吃饭", request_id=request_id).json()["replayed"]
    assert len(client.get("/my/tasks", headers=auth_headers).json()) == 1
    assert len(observed) == 2


def test_qwen_route_keeps_its_response_contract(client, auth_headers, monkeypatch):
    monkeypatch.setattr(qa, "answer_transformer_question", lambda question: TransformerAnswer(
        answer="Existing Qwen answer", model="Qwen3", source_url="https://en.wikipedia.org/wiki/Test",
    ))
    result = client.post("/ai/Qwen3-qa", headers=auth_headers, json={"question": "test"})
    assert result.status_code == 200
    assert result.json() == {
        "answer": "Existing Qwen answer", "model": "Qwen3",
        "source_url": "https://en.wikipedia.org/wiki/Test",
    }


def test_history_task_id_cannot_override_current_database_state(client, auth_headers, monkeypatch):
    scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "吃饭", "description": None})),
        reply("已创建吃饭"),
    )
    first = post_turn(client, auth_headers, "创建吃饭").json()
    task_id = client.get("/my/tasks", headers=auth_headers).json()[0]["id"]
    assert client.delete(f"/my/tasks/{task_id}", headers=auth_headers).status_code == 200
    scripted_model(monkeypatch,
        reply("", call("complete_task", {"task_id": task_id, "completed": True})),
        reply("任务已经不存在。"),
    )
    result = post_turn(client, auth_headers, "我吃完饭了", first["conversation_id"]).json()
    assert result["tool_events"][0]["result"] == {"count": 0}
    assert result["tool_events"][-1]["result"]["status"] == "not_found"
    assert client.get("/my/tasks", headers=auth_headers).json() == []


def test_legacy_tool_operation_key_and_description_conflict_still_work(client, auth_headers):
    user_id = client.get("/me", headers=auth_headers).json()["id"]
    with Session(db_engine) as db:
        user = db.get(User, user_id)
        first = llm.create_task_tool("吃饭", user, db, operation_key="legacy-create", description="先吃饭")
        repeated = llm.create_task_tool("吃饭", user, db, operation_key="legacy-create", description="先吃饭")
        conflict = llm.create_task_tool("吃饭", user, db, operation_key="legacy-create", description="不同描述")
        assert first["replayed"] is False and repeated["replayed"] is True
        assert first["id"] == repeated["id"]
        assert conflict["status"] == "idempotency_conflict"
        assert db.scalar(select(func.count()).select_from(Task)) == 1
