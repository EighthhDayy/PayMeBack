from types import SimpleNamespace

import httpx
import openai

from sqlalchemy.orm import Session
from uuid import UUID

from ai_task_manager import agent_memory, llm
from ai_task_manager.models import AgentConversation
from tests.agent_helpers import call, post_turn, reply, scripted_model
from tests.conftest import test_engine as db_engine


def test_title_generation_summarizes_sanitized_input(monkeypatch):
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(output_text="三天待办规划")

    def options(**kwargs):
        assert kwargs == {"timeout": 6.0, "max_retries": 0}
        return SimpleNamespace(responses=SimpleNamespace(create=create))

    monkeypatch.setattr(llm.client, "with_options", options)
    assert agent_memory.generate_title("帮我安排未来三天的待办，password: private-value") == "三天待办规划"
    assert "private-value" not in captured["input"]
    assert captured["model"] == "gpt-5.6-luna"
    assert captured["store"] is False


def test_new_conversation_persists_summary_once_and_keeps_full_message(client, auth_headers, monkeypatch):
    scripted_model(monkeypatch, reply("先梳理待办。"), reply("继续安排。"))
    prompts = []

    def summarize(prompt):
        prompts.append(prompt)
        return "安排三天待办"

    monkeypatch.setattr(agent_memory, "generate_title", summarize)
    prompt = "工作和生活中的事情混在一起，我想梳理接下来三天最重要的待办，并确定先后顺序。"
    first = post_turn(client, auth_headers, prompt).json()
    listing = client.get("/ai/agent/conversations", headers=auth_headers).json()
    assert listing[0]["title"] == "安排三天待办"
    page = client.get(f"/ai/agent/conversations/{first['conversation_id']}/messages", headers=auth_headers).json()
    assert page["messages"][0]["content"] == prompt
    assert page["conversation"]["title"] == "安排三天待办"
    assert post_turn(client, auth_headers, "先安排明天。", first["conversation_id"]).status_code == 200
    assert prompts == [prompt]


def test_title_failure_preserves_successful_task_request(client, auth_headers, monkeypatch):
    generate_title = agent_memory.generate_title
    scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "整理资料", "description": None})),
        reply("已创建整理资料任务。"),
    )
    monkeypatch.setattr(agent_memory, "generate_title", generate_title)

    def create(**kwargs):
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))

    monkeypatch.setattr(llm.client, "with_options", lambda **kwargs: SimpleNamespace(responses=SimpleNamespace(create=create)))
    prompt = "我想先把工作与生活相关的资料整理清楚，请帮我创建整理资料任务。"
    result = post_turn(client, auth_headers, prompt)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "completed"
    assert len(client.get("/my/tasks", headers=auth_headers).json()) == 1
    title = client.get("/ai/agent/conversations", headers=auth_headers).json()[0]["title"]
    assert len(title) <= agent_memory.MAX_TITLE_LENGTH


def test_legacy_long_titles_are_compact_in_both_read_apis(client, auth_headers, monkeypatch):
    scripted_model(monkeypatch, reply("已收到"))
    first = post_turn(client, auth_headers, "帮我整理任务").json()
    old_title = "我最近总觉得每天很忙，但没推进什么真正重要的事情，希望理清工作和生活中的待办。"
    with Session(db_engine) as db:
        conversation = db.get(AgentConversation, UUID(first["conversation_id"]))
        conversation.title = old_title
        db.commit()
    listing = client.get("/ai/agent/conversations", headers=auth_headers).json()
    page = client.get(f"/ai/agent/conversations/{first['conversation_id']}/messages", headers=auth_headers).json()
    assert len(listing[0]["title"]) <= agent_memory.MAX_TITLE_LENGTH
    assert page["conversation"]["title"] == listing[0]["title"]
    with Session(db_engine) as db:
        assert db.get(AgentConversation, UUID(first["conversation_id"])).title == old_title
