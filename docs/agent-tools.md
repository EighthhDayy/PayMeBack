# Agent 工具、排期与站内提醒

`POST /ai/agent` 继续使用现有 Responses API、`execute_tool`、`AgentRun` / `AgentAction`、请求回执和审批恢复机制。工具从 4 个扩展到 19 个，未新增独立 Agent 执行入口。

## 定义与选择

`task_tool_contracts.py` 是参数、风险和英文描述的统一来源；`tool_schemas.py` 将其生成的严格 Schema 传给真实模型调用。每个描述包含 Purpose、Use When、Do Not Use When、Preconditions、Examples、Performance Hints、Collaboration。示例由相同 Pydantic 模型补齐 nullable 参数，并由测试检查。

| 工具 | 用途 / 风险 |
| --- | --- |
| `create_task` | 创建一个任务；保留原参数 |
| `list_tasks` | 多任务筛选与分页；保留原参数及返回格式 |
| `delete_task` | 永久删除，必须审批；关联依赖、提醒及通知级联删除 |
| `complete_task` | 完成或重新打开，保留原参数 |
| `get_task` | 单个已知 ID 的完整属性和前置依赖 |
| `update_task` | 单个任务属性修改 |
| `batch_create_tasks` | 1–20 个任务原子创建；超过 5 个需审批 |
| `batch_update_tasks` | 1–20 个任务原子修改，必须审批 |
| `get_available_slots` | 在用户明确提供的可用时间窗口内查空闲段 |
| `schedule_task` | 首次安排执行时间 |
| `reschedule_task` | 调整已有排期 |
| `set_task_dependency` | 添加前置依赖，检查环、归属及现有排期 |
| `get_schedule` | 查询时间范围内的完整日程（分页，包含已完成项） |
| `get_task_progress` | 当前状态、完成时间、逾期及计划延迟情况 |
| `get_overdue_tasks` | 截止时间已过且尚未完成的任务 |
| `replan_schedule` | `propose` 保存候选；`apply` 必须审批后执行 |
| `create_reminder` | 创建可持久化的站内提醒 |
| `list_reminders` | 查询提醒及实际投递状态 |
| `generate_progress_report` | 根据真实数据汇总指定范围的任务进度 |

已知单个 ID 优先 `get_task`；多个未知目标用 `list_tasks`。创建和修改多个任务优先批量操作。成功写入的回执已含结果，不要求模型再次查询。协作链只是按需建议。模型决策上限从 5 次扩展到 16 次，仍受上下文预算及既有模型调用限额约束。

当前服务未注册 MCP 工具。历史 `task_agent.py` 的 `/ai/task-agent` 路由没有挂载到 `main.py`，本次没有启用它；实际使用的 19 工具入口是 `/ai/agent`。

## 数据与约束

- 优先级 `priority`：1 最高，4 最低，默认 2。
- 状态 `status`：`pending` / `in_progress` / `completed`。保留旧 `completed` 字段；旧 REST 写入和工具写入通过 ORM flush 钩子同步状态及 `completed_at`。
- `estimated_duration` 单位为分钟。工具允许 1–10080 分钟。
- `due_at` 是截止时间；`scheduled_start_at` / `scheduled_end_at` 是执行区间。所有输入时间必须包含 UTC offset，数据库保存 timezone-aware UTC，工具输出 UTC ISO 8601。无时区输入会报错。服务时间加入 Agent 上下文，避免模型猜测当前日期。
- 排期为半开区间 `[start, end)`，相邻区间不冲突；不同未完成任务不能重叠。排期必须在未来、容纳预计耗时、在截止时间之前，且晚于未完成前置任务的排期结束。
- 开始或完成有依赖的任务前，前置任务必须实际完成。移动前置任务或重新打开已完成任务，也检查对后续任务的影响。
- `update_task.changes` 中 null 表示不修改；用 `clear_fields` 清空 description / estimated_duration / due_at，不允许同时清空及设置同一字段。排期变更使用专用工具。
- 批量操作在保存点内原子执行，任意项失败均回滚该批次。不同工具之间已成功提交的操作仍保留，沿用 Harness 的恢复规则。幂等回执和业务变更同事务提交，重试相同 action 不会重复创建。
- 所有读取先按认证用户隔离。任务写入使用用户行锁，和 REST 写入共享锁以避免并发排期冲突；批准后的属性修改会再次检查任务快照。

## 重规划的两阶段流程

`propose` 需要任务 ID 和明确的 `available_windows`，目标任务必须未完成且有预计耗时。计划按依赖拓扑、最早截止时间、优先级进行连续空闲段的贪心安排，保留其他任务占用。窗口不能重叠，规划跨度最多 31 天。

返回 `plan_id`、新旧时间、未能安排的任务。候选保存在 `schedule_plans`，不会修改任务。无法找到位置并不代表数学上不存在可行方案；可以改变时间窗口、耗时或任务范围再生成。

`apply` 只接受保存的 plan_id，不能夹带修改后的时间。审批界面显示保存的具体方案；审批通过后再次检查归属、24 小时有效期、任务及依赖指纹、当前时间、冲突和截止时间。任何任务未能安排、方案过期或期间数据发生变化，都不执行整批修改。已应用的方案再次执行返回重放回执。

## 真实提醒投递

1. `create_reminder` 只在数据库保存待投递提醒，返回 `delivery: pending_worker`。
2. 现有 `ai_task_manager.maintenance` 每 15 秒扫描到期提醒并将任务送入 RQ 的 `reminders` 队列。入队失败仍保留数据库记录；超过 2 分钟未投递的入队记录可重试。
3. Worker 在同一数据库事务中创建唯一的 `task_notifications` 记录并写入 `delivered_at`。重复 Job 不会重复生成通知。
4. 鉴权接口 `GET /my/notifications?limit=20` 返回当前用户的站内通知，也支持 `before_id` 分页。任务助手左侧显示最近 20 条提醒，每 30 秒刷新。

这是站内通知，不发送邮件、短信、桌面推送，也不接第三方日历。关闭页面时通知仍能持久化投递，下次打开页面可见。数据库、Redis、maintenance 和 worker 都运行时才会自动投递；投递是周期性、可重试处理，不承诺秒级准时。

## 本地启用

新增迁移 `c8d142e9a760`，接在 `b5c372f91864` 后；不会删除旧任务。旧任务默认优先级 2，状态根据 completed 回填；旧已完成任务的真实完成日期未知，保持 NULL。旧 created_at 采用迁移时间，因此报表明确提示这一历史限制。

在已启动本地 PostgreSQL/Redis 的项目开发环境执行：

```bash
uv run alembic -c src/ai_task_manager/alembic.ini upgrade head
uv run rq worker reminders documents --url redis://127.0.0.1:6379/0 --serializer json
# 另一个终端
uv run python -m ai_task_manager.maintenance
```

按原方式启动 API 和前端。Compose 的 worker 已订阅 reminders，开发 Compose 已加入 maintenance；更新容器时先迁移，再启动 API、worker 和 maintenance。没有自动对开发库执行迁移或启动部署。

19 个工具会增加定义上下文。项目使用保守的 UTF-8 字节数作为 token 上界；默认窗口仍为 32768，默认输入预算调整为 30000，输出预留 800。显式配置的小预算仍生效，不会被覆盖；必要上下文超预算会安全停止。可运行 `uv run python scripts/check_tool_contracts.py` 查看当前实际定义开销。

## 验证

```bash
uv run pytest tests/unit/test_task_tools_expansion.py tests/unit/test_task_tools_migration.py tests/unit/test_agent_context.py tests/unit/test_agent_context_phase3b.py tests/unit/test_agent_runtime.py tests/test_agent.py -q
cd frontend
npm run typecheck
npm run build
```

新测试包含 SQLite 真实事务、19 个 Schema/Description 示例、用户隔离、批量回滚/幂等、依赖与日程约束、审批恢复/拒绝/过期快照、站内通知权限和重复投递，以及 PostgreSQL 离线迁移 SQL。

真实 PostgreSQL 的迁移升降级及并发排期测试使用 `TEST_DATABASE_URL` 指定的、名称以 `ai_task_manager_test` 开头的独立测试库。没有该配置时明确跳过。真实 RQ 投递测试还需要 `TEST_REDIS_URL` 指向隔离的 Redis `/15` 数据库；测试使用独立 schema 和随机队列。SQLite 和替身队列测试不能替代这些服务联调。

进度报告统计“创建、截止、完成发生在范围内，或排期与范围重叠”的任务集合，输出当前完成率、范围内完成数、当前逾期数及完成时已超期数。它是当前数据报告，不是过去某日的历史状态快照。
