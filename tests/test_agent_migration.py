import importlib.util
from pathlib import Path
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

from tests.conftest import test_engine as db_engine


def test_agent_migration_upgrade_and_downgrade_preserve_existing_tasks(vector_extension):
    path = Path(__file__).parents[1] / "src/ai_task_manager/alembic/versions/6d2b71c83a40_add_agent_conversations.py"
    spec = importlib.util.spec_from_file_location("agent_memory_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    schema = "agent_migration_" + uuid4().hex
    with db_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        try:
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            connection.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT)")
            connection.exec_driver_sql("INSERT INTO tasks VALUES (1, 'existing task')")
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                assert {"agent_conversations", "agent_turns", "agent_messages"} <= set(inspect(connection).get_table_names(schema=schema))
                migration.downgrade()
            assert connection.exec_driver_sql("SELECT title FROM tasks").scalar_one() == "existing task"
            assert "agent_messages" not in inspect(connection).get_table_names(schema=schema)
        finally:
            connection.exec_driver_sql("SET LOCAL search_path TO public")
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
