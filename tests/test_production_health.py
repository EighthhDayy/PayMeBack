from types import SimpleNamespace
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from ai_task_manager import queue_config, llm
from ai_task_manager.production import validate_settings


def test_live_and_readiness_do_not_call_model(client,monkeypatch):
    monkeypatch.setattr(llm.client.responses,'create',lambda **kwargs: pytest.fail('Health check must not call model'))
    monkeypatch.setattr(queue_config.redis_connection,'ping',lambda: True)
    assert client.get('/health/live').status_code==200
    assert client.get('/health/ready').json()=={'status':'ready'}
    monkeypatch.setattr(queue_config.redis_connection,'ping',lambda: (_ for _ in ()).throw(RedisConnectionError()))
    assert client.get('/health/ready').status_code==503
    assert client.get('/health/live').status_code==200

def test_production_startup_rejects_weak_settings(monkeypatch):
    monkeypatch.setenv('APP_ENV','production')
    monkeypatch.setenv('SECRET_KEY','weak')
    with pytest.raises(RuntimeError,match='SECRET_KEY'):
        validate_settings()
    monkeypatch.setenv('SECRET_KEY','a'*64)
    monkeypatch.setenv('DB_PASSWORD','b'*64)
    monkeypatch.setenv('OPENAI_API_KEY','sk-test-value')
    monkeypatch.setenv('UPLOAD_DIR','/app/uploads')
    monkeypatch.setenv('AI_ALLOWED_USER_IDS','')
    validate_settings()
    monkeypatch.setenv('AI_ALLOWED_USER_IDS','anonymous')
    with pytest.raises(RuntimeError,match='AI_ALLOWED_USER_IDS'):
        validate_settings()
