"""One contract for Responses schemas, validation, descriptions and risk policy."""
import json
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

TaskID = Annotated[int, Field(strict=True, gt=0)]
DateText = Annotated[str, Field(description="ISO 8601 datetime with explicit UTC offset, e.g. 2026-12-01T09:00:00+08:00")]


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TaskRef(Args):
    task_id: TaskID


class Create(Args):
    title: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=4000)


class Complete(TaskRef):
    completed: bool


class ListTasks(Args):
    task_ids: list[TaskID] | None = Field(default=None, max_length=100)
    offset: int | None = Field(default=None, ge=0)
    limit: int | None = Field(default=None, ge=1, le=100)
    completed: bool | None = None


class Changes(Args):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    priority: int | None = Field(default=None, ge=1, le=4, description="1 highest, 4 lowest; null leaves unchanged")
    estimated_duration: int | None = Field(default=None, ge=1, le=10080, description="Minutes; null leaves unchanged")
    due_at: DateText | None = None
    status: Literal["pending", "in_progress", "completed"] | None = None
    clear_fields: list[Literal["description", "estimated_duration", "due_at"]] | None = Field(default=None, max_length=3)

    @model_validator(mode="after")
    def has_changes(self):
        if not any(value is not None and value != [] for value in self.model_dump().values()):
            raise ValueError("Supply at least one change")
        if any(getattr(self, name) is not None for name in self.clear_fields or []):
            raise ValueError("Cannot set and clear the same field")
        return self


class Update(TaskRef):
    changes: Changes


class BatchCreate(Args):
    tasks: list[Create] = Field(min_length=1, max_length=20)


class BatchUpdate(Args):
    updates: list[Update] = Field(min_length=1, max_length=20)


class Range(Args):
    start_at: DateText
    end_at: DateText


class PageRange(Range):
    offset: int | None = Field(default=None, ge=0)
    limit: int | None = Field(default=None, ge=1, le=100)


class Slots(Range):
    min_duration: int = Field(ge=1, le=10080, description="Minimum contiguous free minutes; supplied range is available time")


class Schedule(TaskRef, Range):
    pass


class Dependency(TaskRef):
    depends_on_id: TaskID


class Progress(Args):
    task_ids: list[TaskID] = Field(min_length=1, max_length=100)


class Overdue(Args):
    as_of: DateText | None = None
    offset: int | None = Field(default=None, ge=0)
    limit: int | None = Field(default=None, ge=1, le=100)


class Replan(Args):
    mode: Literal["propose", "apply"]
    task_ids: list[TaskID] | None = Field(default=None, min_length=1, max_length=20)
    available_windows: list[Range] | None = Field(default=None, min_length=1, max_length=31)
    plan_id: str | None = None

    @model_validator(mode="after")
    def valid_mode(self):
        if self.mode == "propose" and (not self.task_ids or not self.available_windows or self.plan_id is not None):
            raise ValueError("Propose needs task_ids and available_windows only")
        if self.mode == "apply" and (not self.plan_id or self.task_ids is not None or self.available_windows is not None):
            raise ValueError("Apply needs only the saved plan_id")
        return self


class Reminder(TaskRef):
    remind_at: DateText
    message: str | None = Field(default=None, min_length=1, max_length=500)


class Reminders(Args):
    task_id: TaskID | None = None
    offset: int | None = Field(default=None, ge=0)
    limit: int | None = Field(default=None, ge=1, le=100)


CONTRACTS = {
    "create_task": Create, "list_tasks": ListTasks, "delete_task": TaskRef, "complete_task": Complete,
    "get_task": TaskRef, "update_task": Update, "batch_create_tasks": BatchCreate,
    "batch_update_tasks": BatchUpdate, "get_available_slots": Slots, "schedule_task": Schedule,
    "reschedule_task": Schedule, "set_task_dependency": Dependency, "get_schedule": PageRange,
    "get_task_progress": Progress, "get_overdue_tasks": Overdue, "replan_schedule": Replan,
    "create_reminder": Reminder, "list_reminders": Reminders, "generate_progress_report": Range,
}
READ_TOOLS = {"list_tasks", "get_task", "get_available_slots", "get_schedule", "get_task_progress",
              "get_overdue_tasks", "list_reminders", "generate_progress_report"}
TOOL_RISK = {name: ("LOW" if name in READ_TOOLS else "MEDIUM") for name in CONTRACTS}
TOOL_RISK.update(delete_task="HIGH", batch_update_tasks="HIGH", replan_schedule="HIGH")


def tool_risk(name, arguments):
    if name == "replan_schedule" and arguments.get("mode") == "propose":
        return "LOW"
    if name == "batch_create_tasks" and len(arguments.get("tasks", [])) > 5:
        return "HIGH"
    return TOOL_RISK[name]


def validate_arguments(name, arguments):
    if name not in CONTRACTS:
        raise ValueError("Unknown tool")
    return CONTRACTS[name].model_validate(arguments).model_dump(exclude_unset=True)


T0 = "2026-12-01T09:00:00+08:00"
T1 = "2026-12-01T10:00:00+08:00"
# purpose, use, avoid, preconditions, user request, args, result, performance, collaboration
DESCRIPTIONS = {
"create_task": ("Create one task (write).", "One new actionable item.", "Several items: use batch_create_tasks; existing item: update_task.", "User requested creation; title is nonblank.", "Add a reading task", {"title":"Read chapter 1","description":None}, "New task ID; initially pending.", "Use returned ID; no confirmation query.", "Optionally schedule_task or create_reminder using that ID."),
"list_tasks": ("Read multiple tasks, with optional filters/pages.", "A task list or identifying unknown IDs.", "One known ID: get_task; sufficient current snapshot: no query.", "Null filters mean all; IDs must belong to current user.", "Show ten unfinished tasks", {"task_ids":None,"offset":0,"limit":10,"completed":False}, "Matching task rows; large context projections may omit fields.", "Request small pages; never infer absence from projected context.", "Use identified IDs in update_task or batch_update_tasks only when requested."),
"delete_task": ("Permanently delete one task and its dependencies/reminders (HIGH risk write).", "Explicit deletion request.", "Completion: complete_task; editing: update_task.", "Known owned ID; Harness approval required.", "Delete task 7", {"task_id":7}, "Pending approval, then deletion receipt.", "Use receipt; do not repeat deletion to verify.", "Resolve ambiguous IDs with list_tasks only if needed."),
"complete_task": ("Set one task's completed flag (write).", "Finish or reopen a task without other edits.", "Multiple attributes: update_task; multiple tasks: batch_update_tasks.", "Known owned ID; completion requires finished prerequisites.", "Finish task 7", {"task_id":7,"completed":True}, "Completed state and completion timestamp updated.", "Returned state is authoritative; skip follow-up reads.", "Use get_task_progress only for a separate progress question."),
"get_task": ("Read one task's full attributes and dependency IDs.", "Exact ID and details are needed.", "Multiple matches or unknown ID: list_tasks; details already known: skip.", "Known owned task ID.", "Show task 7 details", {"task_id":7}, "Task including status, priority, duration and UTC schedule.", "Fetch only the relevant ID.", "Details can inform update_task or schedule_task without another list."),
"update_task": ("Edit one task's attributes (write); null means unchanged, clear_fields removes values.", "Rename, describe, prioritize, set deadline/duration/status.", "Scheduling: schedule_task/reschedule_task; completion only: complete_task.", "Known owned ID; at least one change; offset-aware times.", "Make task 7 urgent", {"task_id":7,"changes":{"priority":1}}, "Updated task; constraints rechecked.", "Combine attribute edits in one call.", "Use reschedule_task separately only if execution times must change."),
"batch_create_tasks": ("Atomically create 1-20 tasks (write); more than five requires approval.", "Save several independent or decomposed actions.", "One task: create_task; existing tasks: batch_update_tasks.", "User authorized creation; each title nonblank.", "Add reading and exercises", {"tasks":[{"title":"Read","description":None},{"title":"Exercises","description":None}]}, "All created IDs, or no tasks on failure.", "Prefer one bounded batch over repeated create_task.", "Use returned IDs for dependencies and scheduling; do not re-list."),
"batch_update_tasks": ("Atomically update 1-20 tasks (HIGH risk write).", "Several known tasks need attribute changes.", "Single item: update_task; bulk schedule: replan_schedule.", "Unique owned IDs; Harness approval required.", "Prioritize tasks 7 and 8", {"updates":[{"task_id":7,"changes":{"priority":1}},{"task_id":8,"changes":{"priority":1}}]}, "All updated or all rolled back; no partial batch.", "Combine edits; use returned rows instead of re-reading.", "Identify targets from existing context or list_tasks if necessary."),
"get_available_slots": ("Read free intervals within one user-supplied availability window.", "Need contiguous time around current unfinished tasks.", "Need booked agenda: get_schedule; already know free times: skip.", "Offset-aware start/end within 31 days; minimum minutes.", "Find one hour free tomorrow morning", {"start_at":T0,"end_at":"2026-12-01T12:00:00+08:00","min_duration":60}, "Free intervals in UTC; no calendar changes.", "Query only the useful window; no automatic working-hours assumptions.", "Pass a suitable interval to schedule_task; execution rechecks conflicts."),
"schedule_task": ("Assign first execution interval to one task (write).", "Unscheduled task and explicit chosen time.", "Already scheduled: reschedule_task; deadline only: update_task.", "Owned unfinished ID; future offset-aware times; enough duration, before deadline and after prerequisites.", "Book task 7 at nine for one hour", {"task_id":7,"start_at":T0,"end_at":T1}, "Scheduled task or structured conflict; no overlapping unfinished task.", "Trust returned schedule; query availability only when needed.", "Use IDs from batch_create_tasks; set dependencies before scheduling."),
"reschedule_task": ("Replace one existing execution interval (write).", "User wants to move a scheduled task.", "Unscheduled: schedule_task; several moves: propose replan_schedule.", "Owned unfinished scheduled task; same constraints as schedule_task.", "Move task 7 to nine tomorrow", {"task_id":7,"start_at":T0,"end_at":T1}, "New interval or unchanged task with conflict error.", "Do not unschedule then schedule; this operation is atomic.", "get_available_slots helps only if alternatives are unknown."),
"set_task_dependency": ("Add prerequisite edge: task_id waits for depends_on_id (write).", "User specifies task order.", "Simple temporal ordering without a prerequisite; removing dependencies is unsupported.", "Both IDs owned and different; no cycles or incompatible existing schedules.", "Task 8 depends on task 7", {"task_id":8,"depends_on_id":7}, "Edge persisted or structured cycle/constraint error.", "Repeated identical edge is harmless.", "Set edges before schedule_task or replan_schedule; completion enforces prerequisites."),
"get_schedule": ("Read booked tasks overlapping a time interval, including completed items.", "User wants agenda or existing bookings.", "Free time only: get_available_slots; general task list: list_tasks.", "Offset-aware range up to 31 days.", "Show tomorrow morning's agenda", {"start_at":T0,"end_at":T1,"offset":0,"limit":50}, "Paged scheduled tasks and total count.", "Bound range/pages; do not query again after successful writes.", "Use alongside get_task_progress only if planning needs both."),
"get_task_progress": ("Read current state, completion time and overdue flag for selected tasks.", "Inspect execution progress of known IDs.", "Aggregate period metrics: generate_progress_report; only late tasks: get_overdue_tasks.", "1-100 owned IDs; no invented percentage completion.", "How are tasks 7 and 8 going?", {"task_ids":[7,8]}, "States and lateness as of server UTC time.", "Read all relevant IDs once.", "Unfinished results can feed replan_schedule if user requests replanning."),
"get_overdue_tasks": ("Read unfinished tasks with deadline strictly before as_of.", "User asks what is overdue.", "Missed schedule without deadline is not overdue; agenda: get_schedule.", "Null as_of uses server time; explicit times require offset.", "List overdue tasks now", {"as_of":None,"offset":0,"limit":50}, "Paged late tasks and total count.", "Use this filter instead of scanning repeated lists.", "Use returned IDs for replan_schedule only on request."),
"replan_schedule": ("Propose a persisted candidate; apply saved candidate as a HIGH risk bulk write.", "Reorder unfinished tasks by prerequisites, deadlines and priority within explicit availability.", "Single move: reschedule_task; never apply an unreviewed candidate.", "Propose: 1-20 owned IDs with durations, 1-31 future windows. Apply: plan_id only plus Harness approval; plan must be fresh and complete.", "Plan tasks 7 and 8 tomorrow morning", {"mode":"propose","task_ids":[7,8],"available_windows":[{"start_at":T0,"end_at":"2026-12-01T12:00:00+08:00"}],"plan_id":None}, "Candidate plan_id, exact proposed changes and unplanned IDs; tasks unchanged.", "Use apply with saved plan_id; no redundant discovery. Failed fit is not proof no feasible solution exists.", "Present candidate; apply revalidates state/constraints after approval. Never force a full tool chain."),
"create_reminder": ("Persist a timed in-app reminder for an owned task (write).", "User requests a notification at an explicit time.", "Scheduling work: schedule_task; no email, SMS or OS push support.", "Future offset-aware time; maintenance and RQ reminders worker must run for delivery.", "Remind me about task 7 at nine", {"task_id":7,"remind_at":T0,"message":None}, "Pending reminder ID; worker later posts to notification inbox, not immediate delivery.", "Use creation receipt; retries with same operation key do not duplicate.", "Can follow task creation; list_reminders only for a later reminder query."),
"list_reminders": ("Read pending and delivered in-app reminders.", "User asks which reminders are set.", "Task agenda: get_schedule; creating: create_reminder.", "Optional owned task ID; bounded page.", "Show task 7 reminders", {"task_id":7,"offset":0,"limit":50}, "Reminder times, delivery timestamps and total count.", "Filter by task when known; no read-after-create confirmation.", "Use create_reminder only if a new reminder is requested."),
"generate_progress_report": ("Read actual completion and overdue metrics for a period cohort.", "User wants aggregate progress over a date range.", "One task detail: get_task; current selected states: get_task_progress.", "Offset-aware range up to 31 days; cohort is tasks created, due, scheduled or completed in range.", "Report December first progress", {"start_at":"2026-12-01T00:00:00+08:00","end_at":"2026-12-02T00:00:00+08:00"}, "Cohort size, current completion rate, completions in period and current overdue count; historical unknown dates disclosed.", "One aggregate request instead of downloading all tasks.", "Use get_overdue_tasks only if user additionally needs individual late tasks."),
}


def _schema(model):
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def expand(value):
        if isinstance(value, list):
            return [expand(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            return expand(definitions[value["$ref"].split("/")[-1]])
        out = {key: ({field: expand(schema) for field, schema in item.items()} if key == "properties" else expand(item))
               for key, item in value.items() if key not in {"title", "default"}}
        if out.get("type") == "object":
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return expand(schema)


def _example(model, args):
    # Strict schemas require every nullable property; examples obey that same contract.
    return model.model_validate(args).model_dump()


def definitions():
    result = []
    for name, model in CONTRACTS.items():
        purpose, use, avoid, pre, request, example, outcome, perf, collaboration = DESCRIPTIONS[name]
        description = (f"Purpose: {purpose}\nUse When: {use}\nDo Not Use When: {avoid}\nPreconditions: {pre}\n"
                       f"Examples: '{request}' -> {json.dumps(_example(model, example), separators=(',', ':'))}; {outcome}\n"
                       f"Performance Hints: {perf}\nCollaboration: {collaboration}")
        result.append({"type":"function", "name":name, "description":description,
                       "parameters":_schema(model), "strict":True})
    return result
