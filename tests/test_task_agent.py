"""Regression tests for the existing Responses API task Agent."""

from tests.agent_helpers import call, post_turn, reply, scripted_model, task_snapshot
from tests.helpers import register_and_login


def test_agent_requires_jwt(client):
    result = post_turn(client, {}, "列出任务")
    assert result.status_code in (401, 403)


def test_agent_creates_task_and_persists(client, auth_headers, monkeypatch):
    scripted_model(monkeypatch,
        reply("", call("create_task", {"title": "测试登录", "description": "保持描述字段"})),
        reply("任务已创建。"),
    )
    result = post_turn(client, auth_headers, "创建测试登录任务")
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload["tool_events"][1]["name"] == "create_task"
    assert payload["tool_events"][1]["status"] == "success"
    tasks = client.get("/my/tasks", headers=auth_headers).json()
    assert [(task["title"], task["description"]) for task in tasks] == [("测试登录", "保持描述字段")]


def test_agent_cannot_complete_another_users_task(client, auth_headers, monkeypatch):
    bob = register_and_login(client, "agent_bob", "agent-b@example.com", "password123")
    task = client.post("/my/tasks", headers=auth_headers, json={"title": "private task"}).json()
    scripted_model(monkeypatch,
        reply("", call("complete_task", {"task_id": task["id"], "completed": True})),
        reply("没有找到该任务。"),
    )
    result = post_turn(client, bob, f"完成任务 {task['id']}")
    assert result.status_code == 200, result.text
    assert result.json()["tool_events"][-1]["status"] == "error"
    assert result.json()["status"] == "error"
    assert client.get("/my/tasks", headers=auth_headers).json()[0]["completed"] is False


def test_agent_lists_only_authenticated_users_tasks(client, auth_headers, monkeypatch):
    bob = register_and_login(client, "reader_bob", "reader-b@example.com", "password123")
    client.post("/my/tasks", headers=auth_headers, json={"title": "private task"})
    client.post("/my/tasks", headers=bob, json={"title": "bob's task"})
    observed = scripted_model(monkeypatch, reply("找到一项任务。"))
    result = post_turn(client, bob, "列出我的任务")
    assert result.status_code == 200
    assert [task["title"] for task in task_snapshot(observed[0]["input"])] == ["bob's task"]
    assert result.json()["tool_events"] == [{
        "name": "list_tasks", "arguments": {}, "result": {"count": 1}, "status": "success",
    }]
