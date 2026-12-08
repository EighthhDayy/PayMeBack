from uuid import uuid4
import secrets
import os
import pytest
import psycopg
from psycopg import sql
from sqlalchemy import URL, create_engine
from sqlalchemy.exc import ProgrammingError

from ai_task_manager import bootstrap, database
from tests.conftest import test_engine as db_engine


def test_fresh_bootstrap_is_repeatable_and_runtime_role_cannot_ddl(monkeypatch):
    original=db_engine.url
    name='ai_task_manager_test_'+uuid4().hex[:12]
    role='atm_test_role_'+uuid4().hex[:12]
    password=secrets.token_hex(32)
    args=dict(host=original.host,port=original.port,user=original.username,password=original.password,dbname='postgres')
    fresh=runtime=None
    with psycopg.connect(**args,autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            for key,value in {'APP_ENV':'development','DB_HOST':original.host,'DB_PORT':str(original.port),'DB_USER':original.username,'DB_PASSWORD':original.password,'DB_NAME':name,'APP_DB_USER':role,'APP_DB_PASSWORD':password}.items():
                monkeypatch.setenv(key,value)
            fresh=create_engine(URL.create('postgresql+psycopg',host=original.host,port=original.port,username=original.username,password=original.password,database=name),echo=False)
            monkeypatch.setattr(database,'engine',fresh)
            bootstrap.main()
            bootstrap.main()
            runtime=create_engine(URL.create('postgresql+psycopg',host=original.host,port=original.port,username=role,password=password,database=name),echo=False)
            with runtime.begin() as connection:
                assert connection.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one()=='c8d142e9a760'
                user_id=connection.exec_driver_sql("INSERT INTO users (username,email) VALUES ('bootstrap-test','test@example.invalid') RETURNING id").scalar_one()
                connection.exec_driver_sql("INSERT INTO tasks (title,user_id) VALUES ('Runtime task',%s)",(user_id,))
                connection.exec_driver_sql("INSERT INTO documents (owner_id,source_id,storage_key) VALUES (%s,'pdf','0123456789abcdef0123456789abcdef.pdf')",(user_id,))
                assert connection.exec_driver_sql('SELECT title FROM tasks').scalar_one()=='Runtime task'
            with runtime.begin() as connection,pytest.raises(ProgrammingError):
                connection.exec_driver_sql('CREATE TABLE forbidden (id int)')
            with runtime.begin() as connection,pytest.raises(ProgrammingError):
                connection.exec_driver_sql('DELETE FROM alembic_version')
        finally:
            if fresh is not None: fresh.dispose()
            if runtime is not None: runtime.dispose()
            assert name.startswith('ai_task_manager_test_') and role.startswith('atm_test_role_')
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))
