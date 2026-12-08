import json
from types import SimpleNamespace
from uuid import uuid4


def call(name, arguments, identifier=None):
    return SimpleNamespace(
        type="function_call", name=name, arguments=json.dumps(arguments, ensure_ascii=False),
        call_id=identifier or uuid4().hex,
    )


def reply(text="", *calls):
    return SimpleNamespace(id="resp_" + uuid4().hex, output=list(calls), output_text=text)


def scripted_model(monkeypatch, *responses):
    from ai_task_manager import agent_memory, llm
    monkeypatch.setattr(agent_memory, "generate_title", agent_memory.short_title)
    iterator = iter(responses)
    observed = []

    def create(**kwargs):
        observed.append(kwargs)
        response = next(iterator)
        if isinstance(response, Exception):
            raise response
        return response(kwargs) if callable(response) else response

    monkeypatch.setattr(llm.client.responses, "create", create)
    return observed


def post_turn(client, headers, prompt, conversation_id=None, request_id=None):
    return client.post("/ai/agent", headers=headers, json={
        "prompt": prompt, "conversation_id": conversation_id,
        "request_id": request_id or str(uuid4()),
    })


def task_snapshot(model_input):
    entry = next(item["content"] for item in model_input if item["content"].startswith("服务器读取的当前任务数据"))
    return json.loads(entry.split("\n", 1)[1])
