# 下一件

支持自然语言任务管理与文档问答的个人工作台。

## Agent 多轮任务对话

任务助手支持持久化会话、历史恢复、真实任务状态检查和原请求重试。接口、事务设计、迁移和验证命令见 [Agent 多轮对话说明](docs/agent-memory.md)。

任务助手现有 19 个工具，支持批量任务、依赖、排期、审批后重规划和真实站内提醒。参数规则、迁移及 Worker 启动方式见 [Agent 工具说明](docs/agent-tools.md)。

## 知识库文档管理

- 知识库页面会显示当前账户所有已索引的文档，包括本次登录前上传的文档。PDF 索引完成后会自动刷新。
- 新上传的 PDF 显示原始文件名。此前未保存文件名的文档和直接索引的纯文本以来源 ID 显示。
- 删除文档会同时删除它的文本片段和向量。旧的共享文档不出现在个人列表里，个人账户不能通过此接口删除它们。
- `GET /ai/documents` 返回 `id`、`source_id`、`filename`、`indexed_at` 和 `chunk_count`。旧记录的文件名和索引时间可能为空。`DELETE /ai/documents/{document_id}` 成功时返回 204，文档不存在或不属于当前账户时返回 404。两者都需要登录。
- 问答接口 `POST /ai/ask-docs` 的 `sources` 返回实际交给模型的检索片段，包含原文、文件名（如有）和 PDF 页码（如有）。页码从 PDF 第一页起计。已有索引的原文可继续引用，重新上传后生成的片段才会记录页码。

### 更新已有的 Docker Compose 环境

在 Windows PowerShell 的项目目录执行。等正在运行的 PDF 任务完成后，再停掉 API 和 Worker，以免旧版本在迁移期间写入索引：

```powershell
docker compose build api worker
docker compose stop api worker
docker compose run --rm --no-deps api uv run --no-sync alembic -c src/ai_task_manager/alembic.ini upgrade head
docker compose up -d api worker
```

在迁移成功后再启动新版 API 和 Worker。迁移直接根据现有的个人文档片段补齐目录，无需重新上传或生成向量。
