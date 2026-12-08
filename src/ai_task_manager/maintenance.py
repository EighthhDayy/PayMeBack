"""Retry committed PDF deletion receipts, independently of request success."""
import logging
import time
from sqlalchemy.orm import Session
from ai_task_manager.database import engine
from ai_task_manager.file_storage import collect_deleted_files
from ai_task_manager.production import validate_settings
from ai_task_manager.reminders import enqueue_due
from ai_task_manager.queue_config import reminder_queue

def main():
    validate_settings()
    while True:
        try:
            with Session(engine) as db:
                collect_deleted_files(db)
        except Exception:
            logging.error('Deferred PDF cleanup failed; will retry')
        try:
            with Session(engine) as db:
                enqueue_due(db, reminder_queue)
        except Exception:
            logging.exception('Reminder dispatch failed; durable pending reminders will retry')
        time.sleep(15)

if __name__ == '__main__':
    main()
