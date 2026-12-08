from langgraph.graph import StateGraph, MessagesState, START, END
from langgraph.checkpoint.memory import InMemorySaver
from langchain_core.messages import AIMessage

from ai_task_manager.llm import client


# 1. 一个节点：负责调用 LLM
def chatbot(state: MessagesState):
    history = []

    for message in state["messages"]:
        if message.type == "human":
            role = "user"
        elif message.type == "ai":
            role = "assistant"
        else:
            continue

        history.append({
            "role": role,
            "content": message.content,
        })

    response = client.responses.create(
        model="gpt-5.6-luna",
        instructions="回答用户的问题，可以参考之前的对话。",
        input=history,
    )

    return {
        "messages": [
            AIMessage(content=response.output_text)
        ]
    }


# 2. 建立 Graph
builder = StateGraph(MessagesState)

builder.add_node("chatbot", chatbot)

builder.add_edge(START, "chatbot")
builder.add_edge("chatbot", END)


# 3. 开启会话记忆
checkpointer = InMemorySaver()
graph = builder.compile(checkpointer=checkpointer)

config = {
    "configurable": {
        "thread_id": "demo-conversation-1"
    }
}


# 4. 第一轮
graph.invoke(
    {
        "messages": [
            {"role": "user", "content": "我叫小明，我喜欢简短的回答。"}
        ]
    },
    config,
)


# 5. 第二轮：只传新消息
result = graph.invoke(
    {
        "messages": [
            {"role": "user", "content": "我叫什么？"}
        ]
    },
    config,
)

print("第二轮回答：", result["messages"][-1].content)

print(
    "会话消息数量：",
    len(graph.get_state(config).values["messages"])
)


