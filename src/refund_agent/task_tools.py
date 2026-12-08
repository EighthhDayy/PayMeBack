"""User-scoped task business operations, called only through the existing dispatcher."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import UUID
from collections import deque

from sqlalchemy import select, func, or_, and_
from ai_task_manager.models import (
    Task, User, TaskDependency, SchedulePlan, TaskReminder, ToolReceipt,
)
from ai_task_manager.task_tool_contracts import READ_TOOLS


class ToolError(ValueError):
    def __init__(self, code, message, **details):
        self.result = {"status": "error", "code": code, "message": message, **details}
        super().__init__(message)


def now():
    return datetime.now(timezone.utc)


def utc(value):
    # SQLite strips offsets in isolated tests; stored values are always UTC.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def stamp(value):
    return utc(value).isoformat() if value else None


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, AttributeError):
        raise ToolError("invalid_time", "Use an ISO 8601 datetime with explicit UTC offset") from None


def interval(args, *, future=False):
    start, end = parse_time(args["start_at"]), parse_time(args["end_at"])
    if end <= start or end - start > timedelta(days=31):
        raise ToolError("invalid_range", "Range must be positive and at most 31 days")
    if future and start < now():
        raise ToolError("past_schedule", "Execution intervals must start in the future")
    return start, end


def lock_user(db, user_id):
    # Shared across all task writers, including REST; prevents cross-run write skew.
    db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()


def owned(db, user_id, task_id):
    task = db.scalar(select(Task).where(Task.user_id == user_id, Task.id == task_id)
                     .execution_options(populate_existing=True))
    if task is None:
        raise ToolError("not_found", "Task not found", task_id=task_id)
    return task


def task_data(task):
    return {"id": task.id, "title": task.title, "description": task.description,
            "completed": task.completed, "status": task.status, "priority": task.priority,
            "estimated_duration": task.estimated_duration,
            **{key: stamp(getattr(task, key)) for key in
               ("due_at", "scheduled_start_at", "scheduled_end_at", "completed_at", "created_at")}}


def task_details(db, task):
    return {**task_data(task), "depends_on_ids": list(db.scalars(
        select(TaskDependency.depends_on_id).where(TaskDependency.task_id == task.id)
        .order_by(TaskDependency.depends_on_id)))}


def user_tasks(db, user_id):
    return db.scalars(select(Task).where(Task.user_id == user_id).order_by(Task.id)).all()


def edges(db, user_id):
    return list(db.execute(select(TaskDependency.task_id, TaskDependency.depends_on_id)
        .join(Task, Task.id == TaskDependency.task_id).where(Task.user_id == user_id)
        .order_by(TaskDependency.task_id, TaskDependency.depends_on_id)))


def validate_world(db, user_id):
    """Validate final state, including dependents affected by an upstream edit."""
    tasks = {task.id: task for task in user_tasks(db, user_id)}
    links = edges(db, user_id)
    graph = {task_id: [] for task_id in tasks}
    for child, parent in links:
        if parent not in tasks:
            raise ToolError("not_found", "Dependency task not found")
        graph[child].append(parent)
    children = {task_id: [] for task_id in tasks}
    degree = {task_id: len(parents) for task_id, parents in graph.items()}
    for child, parent in links:
        children[parent].append(child)
    ready = deque(task_id for task_id, count in degree.items() if count == 0)
    visited = 0
    while ready:
        visited += 1
        for child in children[ready.popleft()]:
            degree[child] -= 1
            if degree[child] == 0:
                ready.append(child)
    if visited != len(tasks):
        raise ToolError("dependency_cycle", "Dependency would create a cycle")
    active = []
    for task in tasks.values():
        for parent_id in graph[task.id]:
            parent = tasks[parent_id]
            if task.status in ("in_progress", "completed") and not parent.completed:
                raise ToolError("dependency_unfinished", "Finish prerequisites before starting/completing this task", task_id=task.id)
            if not task.completed and task.scheduled_start_at and not parent.completed:
                if not parent.scheduled_end_at or utc(parent.scheduled_end_at) > utc(task.scheduled_start_at):
                    raise ToolError("dependency_schedule", "Schedule prerequisite before dependent task", task_id=task.id)
        if task.completed or task.scheduled_start_at is None:
            continue
        start, end = utc(task.scheduled_start_at), utc(task.scheduled_end_at)
        if task.due_at and end > utc(task.due_at):
            raise ToolError("deadline_conflict", "Schedule ends after deadline", task_id=task.id)
        if task.estimated_duration and end - start < timedelta(minutes=task.estimated_duration):
            raise ToolError("duration_conflict", "Interval is shorter than estimated duration", task_id=task.id)
        active.append((start, end, task.id))
    active.sort()
    for previous, current in zip(active, active[1:]):
        if previous[1] > current[0]:
            raise ToolError("schedule_conflict", "Execution intervals overlap", task_ids=[previous[2], current[2]])


def apply_changes(task, changes):
    for field, value in changes.items():
        if field == "clear_fields" or value is None:
            continue
        if field == "title":
            value = value.strip()
            if not value:
                raise ToolError("invalid_arguments", "Title must not be blank")
        if field == "due_at":
            value = parse_time(value)
        setattr(task, field, value)
        if field == "status":
            task.completed = value == "completed"
    for field in changes.get("clear_fields") or []:
        setattr(task, field, None)


def page(db, statement, args):
    total = db.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
    offset, limit = args.get("offset") or 0, args.get("limit") or 50
    rows = db.scalars(statement.offset(offset).limit(limit)).all()
    return rows, {"total_count": total, "offset": offset, "limit": limit, "has_more": offset + len(rows) < total}


def free_slots(start, end, busy, minimum):
    cursor, result = start, []
    for left, right in sorted(busy):
        if right <= cursor or left >= end:
            continue
        if left - cursor >= minimum:
            result.append((cursor, min(left, end)))
        cursor = max(cursor, right)
        if cursor >= end:
            break
    if end - cursor >= minimum:
        result.append((cursor, end))
    return result


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def world_fingerprint(db, user_id):
    return digest({"tasks": [task_data(task) for task in user_tasks(db, user_id)],
                   "dependencies": [list(edge) for edge in edges(db, user_id)]})


def replan(db, user_id, args):
    if args["mode"] == "apply":
        try:
            plan_id = UUID(args["plan_id"])
        except (ValueError, TypeError):
            raise ToolError("invalid_arguments", "Invalid plan ID") from None
        plan = db.scalar(select(SchedulePlan).where(SchedulePlan.id == plan_id, SchedulePlan.user_id == user_id))
        if plan is None:
            raise ToolError("not_found", "Plan not found")
        if plan.applied_at:
            return {"status": "applied", "plan_id": str(plan.id), "replayed": True, **plan.proposal}
        if now() - utc(plan.created_at) > timedelta(hours=24) or plan.fingerprint != world_fingerprint(db, user_id):
            raise ToolError("stale_plan", "Tasks changed or candidate expired; propose a new plan")
        if plan.proposal["unplanned_task_ids"]:
            raise ToolError("incomplete_plan", "Candidate cannot fit all tasks; adjust windows/durations and propose again")
        for change in plan.proposal["changes"]:
            task = owned(db, user_id, change["task_id"])
            start, end = interval(change, future=True)
            task.scheduled_start_at, task.scheduled_end_at = start, end
        db.flush()
        validate_world(db, user_id)
        plan.applied_at = now()
        return {"status": "applied", "plan_id": str(plan.id), **plan.proposal}

    ids = args["task_ids"]
    if len(ids) != len(set(ids)):
        raise ToolError("invalid_arguments", "Task IDs must be unique")
    selected = {task_id: owned(db, user_id, task_id) for task_id in ids}
    if any(task.completed or not task.estimated_duration for task in selected.values()):
        raise ToolError("missing_duration", "Replanning needs unfinished tasks with estimated_duration")
    windows = sorted(interval(window, future=True) for window in args["available_windows"])
    if windows[-1][1] - windows[0][0] > timedelta(days=31):
        raise ToolError("invalid_range", "Planning horizon must be at most 31 days")
    if any(a[1] > b[0] for a, b in zip(windows, windows[1:])):
        raise ToolError("invalid_range", "Availability windows must not overlap")
    all_tasks = {task.id: task for task in user_tasks(db, user_id)}
    links = edges(db, user_id)
    parents = {task_id: [parent for child, parent in links if child == task_id] for task_id in selected}
    busy = [(utc(t.scheduled_start_at), utc(t.scheduled_end_at)) for t in all_tasks.values()
            if t.id not in selected and not t.completed and t.scheduled_start_at]
    fingerprint = world_fingerprint(db, user_id)
    remaining, placed, changes, failed = set(selected), {}, [], []
    while remaining:
        ready = [selected[i] for i in remaining if not any(p in remaining for p in parents[i])]
        if not ready:
            failed.extend(sorted(remaining))
            break
        ready.sort(key=lambda t: (utc(t.due_at) if t.due_at else datetime.max.replace(tzinfo=timezone.utc), t.priority, t.id))
        task = ready[0]
        remaining.remove(task.id)
        earliest = windows[0][0]
        latest = utc(task.due_at) if task.due_at else windows[-1][1]
        blocked = False
        for parent_id in parents[task.id]:
            parent = all_tasks[parent_id]
            if parent.completed:
                continue
            end = placed.get(parent_id) if parent_id in selected else parent.scheduled_end_at
            if end is None:
                blocked = True
                break
            earliest = max(earliest, utc(end))
        # Preserve schedules of dependents outside the selected batch.
        for child, parent in links:
            dependent = all_tasks[child]
            if parent == task.id and child not in selected and not dependent.completed and dependent.scheduled_start_at:
                latest = min(latest, utc(dependent.scheduled_start_at))
        fit = None
        duration = timedelta(minutes=task.estimated_duration)
        if not blocked:
            for left, right in windows:
                slots = free_slots(max(left, earliest), min(right, latest), busy, duration)
                if slots:
                    fit = (slots[0][0], slots[0][0] + duration)
                    break
        if fit is None:
            failed.append(task.id)
            continue
        busy.append(fit)
        placed[task.id] = fit[1]
        changes.append({"task_id": task.id, "start_at": stamp(fit[0]), "end_at": stamp(fit[1]),
                        "previous_start_at": stamp(task.scheduled_start_at), "previous_end_at": stamp(task.scheduled_end_at)})
    proposal = {"changes": changes, "unplanned_task_ids": failed,
                "strategy": "dependency-first, earliest deadline, then priority; greedy contiguous slots"}
    plan = SchedulePlan(user_id=user_id, fingerprint=fingerprint, proposal=proposal)
    db.add(plan)
    db.flush()
    return {"status": "proposed", "plan_id": str(plan.id), **proposal}


def _dispatch(name, args, db, user_id):
    if name == "get_task":
        return task_details(db, owned(db, user_id, args["task_id"]))
    if name in ("update_task", "batch_update_tasks"):
        updates = args["updates"] if name == "batch_update_tasks" else [args]
        ids = [item["task_id"] for item in updates]
        if len(set(ids)) != len(ids):
            raise ToolError("invalid_arguments", "Task IDs must be unique")
        tasks = [owned(db, user_id, task_id) for task_id in ids]
        for task, update in zip(tasks, updates):
            apply_changes(task, update["changes"])
        db.flush()
        validate_world(db, user_id)
        return {"status": "updated", "tasks": [task_data(task) for task in tasks]}
    if name == "batch_create_tasks":
        tasks = []
        for item in args["tasks"]:
            title = item["title"].strip()
            if not title:
                raise ToolError("invalid_arguments", "Title must not be blank")
            task = Task(user_id=user_id, title=title, description=item.get("description"))
            db.add(task)
            tasks.append(task)
        db.flush()
        return {"status": "created", "tasks": [task_data(task) for task in tasks]}
    if name in ("schedule_task", "reschedule_task"):
        task = owned(db, user_id, args["task_id"])
        if task.completed:
            raise ToolError("completed_task", "Reopen completed task before scheduling")
        if (task.scheduled_start_at is not None) != (name == "reschedule_task"):
            raise ToolError("schedule_state", "Use schedule_task for first booking and reschedule_task for an existing booking")
        task.scheduled_start_at, task.scheduled_end_at = interval(args, future=True)
        db.flush()
        validate_world(db, user_id)
        return {"status": "scheduled", "task": task_data(task)}
    if name == "set_task_dependency":
        task, parent = owned(db, user_id, args["task_id"]), owned(db, user_id, args["depends_on_id"])
        if task.id == parent.id:
            raise ToolError("dependency_cycle", "A task cannot depend on itself")
        edge = db.get(TaskDependency, (task.id, parent.id))
        if edge is None:
            db.add(TaskDependency(task_id=task.id, depends_on_id=parent.id))
            db.flush()
            validate_world(db, user_id)
        return {"status": "dependency_set", "task_id": task.id, "depends_on_id": parent.id}
    if name == "get_available_slots":
        start, end = interval(args)
        tasks = db.scalars(select(Task).where(Task.user_id == user_id, Task.completed.is_(False),
            Task.scheduled_start_at < end, Task.scheduled_end_at > start)).all()
        slots = free_slots(start, end, [(utc(t.scheduled_start_at), utc(t.scheduled_end_at)) for t in tasks],
                           timedelta(minutes=args["min_duration"]))
        return {"slots": [{"start_at": stamp(left), "end_at": stamp(right), "minutes": int((right-left).total_seconds()/60)}
                          for left, right in slots], "timezone": "UTC"}
    if name == "get_schedule":
        start, end = interval(args)
        tasks, meta = page(db, select(Task).where(Task.user_id == user_id,
            Task.scheduled_start_at < end, Task.scheduled_end_at > start).order_by(Task.scheduled_start_at, Task.id), args)
        return {"tasks": [task_data(task) for task in tasks], **meta, "timezone": "UTC"}
    if name == "get_task_progress":
        at = now()
        tasks = [owned(db, user_id, task_id) for task_id in dict.fromkeys(args["task_ids"])]
        return {"as_of": stamp(at), "tasks": [{**task_data(t),
            "overdue": bool(not t.completed and t.due_at and utc(t.due_at) < at),
            "schedule_delayed": bool(not t.completed and t.scheduled_end_at and utc(t.scheduled_end_at) < at)} for t in tasks]}
    if name == "get_overdue_tasks":
        at = parse_time(args["as_of"]) if args.get("as_of") else now()
        tasks, meta = page(db, select(Task).where(Task.user_id == user_id, Task.completed.is_(False), Task.due_at < at)
                           .order_by(Task.due_at, Task.id), args)
        return {"tasks": [task_data(task) for task in tasks], "as_of": stamp(at), **meta}
    if name == "replan_schedule":
        return replan(db, user_id, args)
    if name == "create_reminder":
        task = owned(db, user_id, args["task_id"])
        at = parse_time(args["remind_at"])
        if at <= now():
            raise ToolError("past_reminder", "Reminder time must be in the future")
        message = args.get("message") or f"任务提醒：{task.title}"
        if not message.strip():
            raise ToolError("invalid_arguments", "Reminder message must not be blank")
        reminder = TaskReminder(user_id=user_id, task_id=task.id, remind_at=at, message=message)
        db.add(reminder)
        db.flush()
        return {"status": "reminder_pending", "reminder_id": reminder.id, "task_id": task.id,
                "remind_at": stamp(at), "channel": "in_app", "delivery": "pending_worker"}
    if name == "list_reminders":
        query = select(TaskReminder).where(TaskReminder.user_id == user_id).order_by(TaskReminder.remind_at, TaskReminder.id)
        if args.get("task_id") is not None:
            owned(db, user_id, args["task_id"])
            query = query.where(TaskReminder.task_id == args["task_id"])
        rows, meta = page(db, query, args)
        return {"reminders": [{"id": r.id, "task_id": r.task_id, "remind_at": stamp(r.remind_at),
                 "message": r.message, "delivered_at": stamp(r.delivered_at),
                 "status": "delivered" if r.delivered_at else "pending"} for r in rows], **meta}
    if name == "generate_progress_report":
        start, end = interval(args)
        cohort = select(Task).where(Task.user_id == user_id, or_(
            and_(Task.created_at >= start, Task.created_at < end),
            and_(Task.due_at >= start, Task.due_at < end),
            and_(Task.completed_at >= start, Task.completed_at < end),
            and_(Task.scheduled_start_at < end, Task.scheduled_end_at > start)))
        table = cohort.subquery()
        def count(*conditions):
            return db.scalar(select(func.count()).select_from(table).where(*conditions))
        total = count()
        completed = count(table.c.completed.is_(True))
        return {"start_at": stamp(start), "end_at": stamp(end), "as_of": stamp(now()),
                "cohort": "created, due, completed in range or scheduled overlapping range",
                "total_tasks": total, "completed_tasks": completed,
                "completion_rate": completed / total if total else 0.0,
                "completed_in_period": count(table.c.completed_at >= start, table.c.completed_at < end),
                "overdue_tasks": count(table.c.completed.is_(False), table.c.due_at < now()),
                "completed_late": count(table.c.completed.is_(True), table.c.completed_at > table.c.due_at),
                "unknown_completion_dates": count(table.c.completed.is_(True), table.c.completed_at.is_(None)),
                "note": "Current cohort state, not a historical snapshot; legacy creation dates start at migration."}
    raise ToolError("unknown_tool", "Unknown task tool")


def execute_extended(name, args, db, current_user, operation_key=None, *, commit=True):
    user_id = current_user.id
    write = name not in READ_TOOLS
    try:
        if write:
            lock_user(db, user_id)
        with db.begin_nested():
            fingerprint = digest([name, args])
            receipt = db.get(ToolReceipt, (user_id, operation_key)) if write and operation_key else None
            if receipt is not None:
                if receipt.fingerprint != fingerprint:
                    raise ToolError("idempotency_conflict", "Operation key was used for different arguments")
                result = {**receipt.result, "replayed": True}
            else:
                result = _dispatch(name, args, db, user_id)
                if write and operation_key:
                    db.add(ToolReceipt(user_id=user_id, operation_key=operation_key, fingerprint=fingerprint, result=result))
            db.flush()
        if commit and write:
            db.commit()
        return result
    except ToolError as error:
        if commit and write:
            db.rollback()
        return error.result
