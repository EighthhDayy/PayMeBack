"""Add tool event reporting to the existing run_agent() without replacing its logic.

Usage from AI Task Manager repository root:
    python3 scripts/enable_existing_agent_trace.py

Only patches the run_agent function. Creates .bak backup. Does not register another route.
The patch is intentionally strict: if expected text differs, exit without writing.
"""
from __future__ import annotations

import ast
from pathlib import Path
import shutil
import sys

ROOT = Path.cwd()
FILE = ROOT / "src/ai_task_manager/llm.py"


def replace_once(source: str, old: str, new: str, label: str) -> str:
    n = source.count(old)
    if n != 1:
        raise RuntimeError(f"[{label}] Expected exactly one match, found {n}; no changes saved.")
    return source.replace(old, new, 1)


def patch_run_agent(source: str) -> str:
    marker = "def run_agent("
    idx = source.find(marker)
    if idx < 0:
        raise RuntimeError("run_agent() not found; no changes saved.")
    start = source[:idx]
    section = source[idx:]
    if '"tool_events": tool_events' in section:
        raise RuntimeError("run_agent already appears to return tool_events; no changes saved.")

    section = replace_once(section,
        "    successful_actions = []\n",
        "    successful_actions = []\n    tool_events = []\n",
        "initialize trace")

    section = replace_once(section,
        "            return response.output_text\n",
        '            return {"answer": response.output_text, "tool_events": tool_events}\n',
        "final answer")

    section = replace_once(section,
        '                db.rollback()\n\n                # 遇到异常',
        '''                db.rollback()
                tool_events.append({
                    "name": tool_call.name,
                    "arguments": {},
                    "result": {"code": "database_error"},
                    "status": "error",
                })

                # 遇到异常''',
        "database error event")

    section = replace_once(section,
        '''                        "failed_tool_outcome": "unconfirmed",
                    }''',
        '''                        "failed_tool_outcome": "unconfirmed",
                        "answer": "数据库操作失败；如果涉及写入，请先检查任务列表确认结果。",
                        "tool_events": tool_events,
                    }''',
        "database error response")

    section = replace_once(section,
        '            if tool_call.name == "create_task" and isinstance(result, dict) and result.get("status") == "created":',
        '''            # Record actual execution, not the model's claimed action. Whitelist safe fields.
            try:
                raw_args = json.loads(tool_call.arguments or "{}")
            except (ValueError, TypeError):
                raw_args = {}
            visible_args = ({k: raw_args[k] for k in ("title", "description", "task_id", "id") if k in raw_args}
                            if isinstance(raw_args, dict) else {})
            if isinstance(result, dict):
                visible_result = {k: result[k] for k in ("status", "id", "title", "description", "completed", "message", "code") if k in result}
            elif isinstance(result, list):
                visible_result = {"count": len(result)}
            else:
                visible_result = {"type": type(result).__name__}
            failed_statuses = {"error", "failed", "not_found", "denied"}
            event_status = ("error" if isinstance(result, dict) and result.get("status") in failed_statuses else "success")
            tool_events.append({
                "name": tool_call.name,
                "arguments": visible_args,
                "result": visible_result,
                "status": event_status,
            })

            if tool_call.name == "create_task" and isinstance(result, dict) and result.get("status") == "created":''',
        "record executed tool")

    out = start + section
    ast.parse(out)
    return out


def main() -> int:
    if not FILE.exists():
        print(f"Missing {FILE}; run from the ai-task-manager repository root", file=sys.stderr)
        return 1
    original = FILE.read_text(encoding="utf-8")
    try:
        updated = patch_run_agent(original)
    except (RuntimeError, SyntaxError) as exc:
        print(f"Not changed: {exc}", file=sys.stderr)
        return 1
    backup = FILE.with_name("llm.py.before-agent-trace.bak")
    if backup.exists():
        print(f"Not changed: backup already exists: {backup}", file=sys.stderr)
        return 1
    shutil.copy2(FILE, backup)
    FILE.write_text(updated, encoding="utf-8")
    print(f"Patched {FILE}")
    print(f"Backup: {backup}")
    print("run_agent now returns {answer, tool_events} on successful completion.")
    print("No tool signatures, database writes, or model IDs were changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
