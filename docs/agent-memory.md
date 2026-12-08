# Agent 持久化多轮对话

任务助手通过 PostgreSQL 保存对话。打开“智能助手 → 任务助手”，可以新建对话、选择历史对话、加载更早的消息，或在刷新和重新登录后继续当前对话。

## 存储与请求

- `agent_conversations` 保存所属用户、标题和时间。
- `agent_turns` 保存用户范围内唯一的 `request_id`、请求指纹及完整响应回执。
- `agent_messages` 保存每轮用户消息和助手回复，助手消息附带实际工具执行记录。数据库约束确保一轮只有一条用户消息和一条助手消息。

原有请求仍然有效。省略 `conversation_id` 时会创建新会话。

```json
{
  "prompt": "我吃完饭了",
  "request_id": "当前逻辑请求的 UUID",
  "conversation_id": "会话 UUID，或 null"
}
```

成功响应包含 `answer`、`conversation_id`、`request_id`、`tool_events`、`status` 和 `replayed`。

| 接口 | 用途 |
| --- | --- |
| `POST /ai/agent` | 创建或继续一轮对话 |
| `GET /ai/agent/conversations?offset=0&limit=20` | 分页查询当前账户的会话 |
| `GET /ai/agent/conversations/{id}/messages?limit=50&before_id=123` | 查询消息，按消息编号向前翻页 |
| `GET /ai/agent/requests/{request_id}` | 查询已保存的请求回执 |

上述接口均使用现有 JWT 鉴权。跨用户会话和回执查询返回 404。

## 一致性与执行

每轮先实际执行 `list_tasks`，将当前任务状态作为模型输入并记录工具事件。写入前校验 ID 来自本轮数据库结果，并锁定对应任务，检查标题和状态是否发生变化。同名和相近标题的匹配采用保守检查，可能要求用户提供任务编号。

现有 `run_agent()` 继续负责 Responses API 和多步工具循环。工具函数默认仍自行提交，供原有直接调用使用。会话调用通过 `commit_tools=False` 将最终提交交给会话层。

- 单个工具失败时回滚该工具的保存点，已经成功的操作和失败记录一并保存，响应状态为 `partial_failure` 或 `error`。
- 任务变更、两条消息和请求回执在同一个数据库事务中提交。消息保存失败会回滚本轮任务变更。
- 提交结果不确定时返回 503。客户端保留原请求编号，重试时先检查回执。
- 同一账户的 Agent 请求通过 PostgreSQL 事务级锁串行化。正在处理另一轮时返回 409，客户端可稍后重试原请求。不同账户相互独立。
- 同一用户重复使用 `request_id` 会重放回执。相同编号配上不同问题或会话会返回 409。
- 创建任务继续使用原有 `request_id:create:序号` 操作键和任务表唯一约束。

React 按用户编号保存当前会话指针和待确认请求。恢复时会查询后端回执，处理成功响应丢失的情况。“重试原请求”会复用原编号和原始请求内容。

## 上下文边界

模型历史最多读取最近 20 条消息，每条最多约 4000 字符，总历史最多 16000 字符。完整历史保存在数据库，页面可以分页读取。历史上下文仅包含当前会话的用户消息和助手回复。

可识别的 Bearer 凭据、JWT、API 密钥和带标签的密码会在进入上下文及保存消息前脱敏。工具记录按安全字段白名单保存。任务标题和描述作为数据处理。

原有单轮工具循环中的 `previous_response_id` 继续用于该轮内的工具结果续传，每次调用都重新发送执行约束。实现参考 [OpenAI 会话状态文档](https://developers.openai.com/api/docs/guides/conversation-state) 和 [Function Calling 文档](https://developers.openai.com/api/docs/guides/function-calling)。

## 更新本地 Docker 环境

在项目目录的 Windows PowerShell 中逐条执行，迁移成功后再启动新版 API。

```powershell
docker compose build api
docker compose run --rm --no-deps api uv run --no-sync alembic -c src/ai_task_manager/alembic.ini upgrade head
docker compose up -d api
```

新增迁移为 `6d2b71c83a40`，接在 `3c7a1f5e9b24` 后。迁移新增三张表。

在原来的 WSL 前端终端停止 Vite，再重新启动。

```bash
cd /mnt/c/Users/niu19/projects/ai-task-manager/frontend
npm run dev -- --strictPort
```

## 验证

```bash
uv run pytest
cd frontend
npm run typecheck
npm run build
```

Pytest 使用独立的 `ai_task_manager_test` 数据库，也可通过测试进程的 `TEST_DATABASE_URL` 指定名称以 `ai_task_manager_test_` 开头的临时数据库。测试会重建测试库中的表。该数据库需要安装 pgvector 扩展。

自动测试使用可控的模型响应和真实 PostgreSQL，覆盖三轮对话、隔离、回执重放、并发锁、上下文截断、部分失败、消息保存失败和提交确认丢失。迁移测试在独立 schema 中验证升降级及已有任务保留。
