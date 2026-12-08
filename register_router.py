"""Safely register the independent task-agent router without replacing main.py."""
from pathlib import Path

p = Path(__file__).resolve().parent / 'main.py'
if not p.exists():
    raise SystemExit('请把 register_router.py 复制到 ai-task-manager 项目根目录再运行。')
s = p.read_text()
if 'app.include_router(task_agent.router)' in s:
    print('Task Agent router already registered.')
    raise SystemExit(0)
anchor = 'app.include_router(qa.router)'
if anchor not in s:
    raise SystemExit('未找到 qa.router 注册位置；未修改 main.py，请手动注册。')
if 'from ai_task_manager.routers import task_agent' not in s:
    s = 'from ai_task_manager.routers import task_agent\n' + s
s = s.replace(anchor, anchor + '\napp.include_router(task_agent.router)', 1)
p.write_text(s)
print('已注册 /ai/task-agent 路由；请重启 FastAPI。')
