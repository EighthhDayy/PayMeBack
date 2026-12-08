"""One-shot privileged bootstrap; the API uses a separate DML-only DB role."""
import os
from pathlib import Path
import psycopg
from psycopg import sql
from alembic import command
from alembic.config import Config
from ai_task_manager.production import validate_settings

def main():
    validate_settings()
    app_user = os.environ['APP_DB_USER']
    app_password = os.environ['APP_DB_PASSWORD']
    if app_user == os.environ['DB_USER'] or len(app_password) < 32:
        raise RuntimeError('Use a separate application role with a strong password')
    args = dict(host=os.environ['DB_HOST'], port=int(os.getenv('DB_PORT','5432')),
        dbname=os.environ['DB_NAME'], user=os.environ['DB_USER'], password=os.environ['DB_PASSWORD'], connect_timeout=5)
    with psycopg.connect(**args, autocommit=True) as db:
        db.execute('CREATE EXTENSION IF NOT EXISTS vector')
        exists = db.execute('SELECT 1 FROM pg_roles WHERE rolname=%s',(app_user,)).fetchone()
        action = 'ALTER' if exists else 'CREATE'
        db.execute(sql.SQL(action+' ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}').format(sql.Identifier(app_user),sql.Literal(app_password)))
    config = Config(str(Path(__file__).parent / 'alembic.ini'))
    command.upgrade(config,'head')
    with psycopg.connect(**args, autocommit=True) as db:
        role = sql.Identifier(app_user)
        db.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(args['dbname']),role))
        db.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(role))
        db.execute(sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}').format(role))
        db.execute(sql.SQL('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}').format(role))
        db.execute(sql.SQL('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}').format(role))
        db.execute(sql.SQL('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {}').format(role))
        db.execute(sql.SQL('REVOKE ALL ON TABLE alembic_version FROM {}').format(role))
        db.execute(sql.SQL('GRANT SELECT ON TABLE alembic_version TO {}').format(role))
    print('Database bootstrap and migrations completed')

if __name__ == '__main__':
    main()
