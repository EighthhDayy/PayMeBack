from types import SimpleNamespace
from uuid import UUID

import ai_task_manager.llm as llm


def test_agent_returns_text_without_tool_calls(monkeypatch):

    # 假装 LLM 返回了一个普通回答
    fake_response = SimpleNamespace(
        id="resp_test_1",
        output=[],
        output_text="Hello from fake model",
    )

    # 用我们的假函数替换真实 API 调用
    def fake_create(**kwargs):
        return fake_response

    monkeypatch.setattr(
        llm.client.responses,
        "create",
        fake_create,
    )

    result = llm.run_agent(
        user_input="Say hello",
        request_id=UUID("00000000-0000-4000-8000-000000000001"),
        db=None,
        current_user=None,
    )

    assert result["answer"] == "Hello from fake model"
    assert result["tool_events"] == []
    assert result["status"] == "completed"
