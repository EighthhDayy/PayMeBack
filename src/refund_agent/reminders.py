"""Durable outbox -> RQ -> in-app inbox. Delivery is idempotent in PostgreSQL."""
from datetime import timedelta
from sqlalchemy import select, or_
from sqlalchemy.orm import Session
from ai_task_manager.models import TaskReminder, TaskNotification, Task
from ai_task_manager.task_tools import now, utc


def enqueue_due(db, queue, *, batch_size=100):
    at = now()
    pending = db.scalars(select(TaskReminder).where(
        TaskReminder.delivered_at.is_(None), TaskReminder.remind_at <= at,
        or_(TaskReminder.queued_at.is_(None), TaskReminder.queued_at < at - timedelta(minutes=2)))
        .order_by(TaskReminder.remind_at).limit(batch_size).with_for_update(skip_locked=True)).all()
    for reminder in pending:
        # Lost enqueue/commit acknowledgements may produce duplicate jobs. The inbox
        # row and delivered_at are committed atomically and uniquely keyed by reminder.
        queue.enqueue("ai_task_manager.reminders.deliver_reminder", reminder.id,
                      job_timeout=60, result_ttl=3600, failure_ttl=86400)
        reminder.queued_at = at
    db.commit()
    return len(pending)


def deliver_in_session(db, reminder_id):
    reminder = db.scalar(select(TaskReminder).where(TaskReminder.id == reminder_id).with_for_update())
    if reminder is None or reminder.delivered_at is not None or utc(reminder.remind_at) > now():
        return False
    task = db.scalar(select(Task).where(Task.id == reminder.task_id, Task.user_id == reminder.user_id))
    if task is None:
        return False
    db.add(TaskNotification(reminder_id=reminder.id, user_id=reminder.user_id, message=reminder.message))
    reminder.delivered_at = now()
    db.commit()
    return True


def deliver_reminder(reminder_id):
    from ai_task_manager.database import engine
    with Session(engine) as db:
        return deliver_in_session(db, reminder_id)
