"""Offline PostgreSQL DDL checks; optional real migration roundtrip with TEST_DATABASE_URL."""
from importlib.util import spec_from_file_location, module_from_spec
from io import StringIO
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta

from ai_task_manager import llm
from ai_task_manager.models import Base, User, Task, TaskDependency, SchedulePlan, TaskReminder, TaskNotification, ToolReceipt
from ai_task_manager.task_tools import now, stamp
from tests.agent_helpers import call


def migration_module():
    path = Path(__file__).resolve().parents[2] / "src/ai_task_manager/alembic/versions/c8d142e9a760_expand_task_tools.py"
    spec = spec_from_file_location("expanded_task_migration", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_postgresql_migration_ddl_preserves_legacy_completion_evidence():
    buffer = StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql":True,"output_buffer":buffer})
    with Operations.context(context):
        migration_module().upgrade()
        migration_module().downgrade()
    sql = buffer.getvalue()
    assert "UPDATE tasks SET status = 'completed' WHERE completed = true" in sql
    assert "UPDATE tasks SET completed_at" not in sql
    for table in ("task_dependencies", "schedule_plans", "task_reminders", "task_notifications", "task_tool_receipts"):
        assert f"CREATE TABLE {table}" in sql and f"DROP TABLE {table}" in sql
    assert "TIMESTAMP WITH TIME ZONE" in sql and "ON DELETE CASCADE" in sql
    assert "ck_task_completion" in sql


@pytest.fixture
def postgres_engine():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for real PostgreSQL migration/concurrency tests")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or not (parsed.database or "").startswith("ai_task_manager_test"):
        raise RuntimeError("A separate ai_task_manager_test database is required")
    engine = create_engine(url)
    yield engine
    engine.dispose()


def test_real_postgresql_migration_roundtrip(postgres_engine):
    schema = "tools_test_" + uuid4().hex
    with postgres_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        try:
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            connection.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, completed BOOLEAN NOT NULL)")
            connection.exec_driver_sql("INSERT INTO tasks VALUES (1, 'old pending', false), (2, 'old complete', true)")
            with Operations.context(MigrationContext.configure(connection)):
                migration_module().upgrade()
                assert connection.exec_driver_sql("SELECT status FROM tasks ORDER BY id").scalars().all() == ["pending","completed"]
                assert connection.exec_driver_sql("SELECT completed_at FROM tasks WHERE id=2").scalar_one() is None
                assert "task_reminders" in inspect(connection).get_table_names(schema=schema)
                migration_module().downgrade()
            assert connection.exec_driver_sql("SELECT title FROM tasks ORDER BY id").scalars().all() == ["old pending","old complete"]
        finally:
            connection.exec_driver_sql("SET LOCAL search_path TO public")
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture
def isolated_postgres(postgres_engine):
    schema = "tools_test_" + uuid4().hex
    with postgres_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    scoped = postgres_engine.execution_options(schema_translate_map={None:schema})
    try:
        Base.metadata.create_all(scoped, tables=[model.__table__ for model in
            (User, Task, TaskDependency, SchedulePlan, TaskReminder, TaskNotification, ToolReceipt)])
        with Session(scoped) as db:
            db.add(User(id=1, username="test", email="test@local"))
            db.add_all([Task(id=1, user_id=1, title="one"), Task(id=2, user_id=1, title="two")])
            db.commit()
        yield scoped
    finally:
        with postgres_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')


def test_real_concurrent_schedule_cannot_double_book(isolated_postgres):
    barrier = Barrier(2)
    start = now()+timedelta(days=2)
    def book(task_id):
        with Session(isolated_postgres) as db:
            user = db.get(User, 1)
            barrier.wait(timeout=10)
            return llm.execute_tool(call("schedule_task", {"task_id":task_id, "start_at":stamp(start),
                "end_at":stamp(start+timedelta(hours=1))}), db=db, current_user=user)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(book, [1,2]))
    assert sorted(result["status"] for result in results) == ["error","scheduled"]
    assert next(result for result in results if result["status"] == "error")["code"] == "schedule_conflict"


def test_real_rq_worker_posts_one_inbox_notification(isolated_postgres, monkeypatch):
    redis_url = os.getenv("TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("Set TEST_REDIS_URL to an isolated Redis database /15")
    from redis import Redis
    from rq import Queue, SimpleWorker
    from rq.serializers import JSONSerializer
    from ai_task_manager import database
    from ai_task_manager.reminders import enqueue_due
    from sqlalchemy import select, func
    redis = Redis.from_url(redis_url)
    assert redis.connection_pool.connection_kwargs.get("db") == 15, "Use Redis DB 15 for these tests"
    queue = Queue("task-tools-test-"+uuid4().hex, connection=redis, serializer=JSONSerializer)
    monkeypatch.setattr(database, "engine", isolated_postgres)
    try:
        with Session(isolated_postgres) as db:
            reminder = TaskReminder(task_id=1, user_id=1, remind_at=now()-timedelta(seconds=1), message="test")
            db.add(reminder)
            db.commit()
            reminder_id = reminder.id
            assert enqueue_due(db, queue) == 1
        queue.enqueue("ai_task_manager.reminders.deliver_reminder", reminder_id)
        SimpleWorker([queue], connection=redis, serializer=JSONSerializer).work(burst=True)
        with Session(isolated_postgres) as db:
            assert db.scalar(select(func.count()).select_from(TaskNotification)) == 1
            assert db.get(TaskReminder, reminder_id).delivered_at is not None
    finally:
        queue.delete(delete_jobs=True)
