from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4
import os

import jwt
import pytest
from fastapi import HTTPException
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from ai_task_manager import ai_budget, auth, document_jobs, ingestion, llm, agent_memory, queue_config
from ai_task_manager.file_storage import save_pdf, file_path, collect_deleted_files, queue_deletion
from ai_task_manager.models import Document, StoredFileDeletion
from tests.agent_helpers import reply, post_turn
from tests.conftest import test_engine as db_engine
from tests.helpers import register_and_login
from tests.test_documents import make_pdf


@pytest.fixture
def quota_redis(monkeypatch):
    # Never flush a database or touch application quota/queue keys.
    redis = Redis(host='127.0.0.1', port=6379, db=15, socket_connect_timeout=2, socket_timeout=3)
    try:
        redis.ping()
    except RedisConnectionError:
        pytest.skip('A local Redis is required for atomic quota integration tests')
    namespace = 'pytest_'+uuid4().hex
    monkeypatch.setattr(queue_config,'redis_connection',redis)
    monkeypatch.setattr(queue_config,'document_queue',SimpleNamespace(count=0))
    monkeypatch.setenv('APP_ENV','production')
    monkeypatch.setenv('AI_ENABLED','true')
    monkeypatch.setenv('AI_ALLOWED_USER_IDS','1,2')
    monkeypatch.setenv('AI_REDIS_NAMESPACE',namespace)
    monkeypatch.setenv('AI_USER_DAILY_CALLS','20')
    monkeypatch.setenv('AI_GLOBAL_DAILY_CALLS','7')
    monkeypatch.setenv('AI_USER_MINUTE_CALLS','20')
    monkeypatch.setenv('AI_MAX_CONCURRENT','50')
    yield redis, namespace
    keys=list(redis.scan_iter(namespace+':*'))
    if keys:
        redis.delete(*keys)
    redis.close()


def test_registration_does_not_return_password_hash(client):
    response=client.post('/users',json={'username':'safe-user','email':'safe@example.com','password':'test-password'})
    assert response.status_code==201
    assert set(response.json())=={'id','username'}

def test_stream_requires_authentication(client, monkeypatch):
    def forbidden(**kwargs):
        pytest.fail('Anonymous request reached model')
    monkeypatch.setattr(llm.client.responses,'create',forbidden)
    assert client.post('/ai/stream',json={'prompt':'hello'}).status_code==401

def test_malformed_signed_jwt_subject_returns_401(client):
    token=jwt.encode({'sub':'not-a-number'},auth.SECRET_KEY,algorithm='HS256')
    assert client.get('/me',headers={'Authorization':'Bearer '+token}).status_code==401

def test_production_rejects_unapproved_ai_but_allows_tasks(client, auth_headers, monkeypatch):
    monkeypatch.setenv('APP_ENV','production')
    monkeypatch.setenv('AI_ALLOWED_USER_IDS','')
    assert client.post('/my/tasks',headers=auth_headers,json={'title':'普通待办'}).status_code==201
    for url, payload in [('/ai/agent',{'prompt':'hello','request_id':str(uuid4())}),('/ai/stream',{'prompt':'hello'}),('/ai/ask-docs',{'question':'hello'}),('/ai/improve-task',{'title':'hello'}),('/ai/documents',{'source_id':'sample','text':'text'})]:
        result=client.post(url,headers=auth_headers,json=payload)
        assert result.status_code==403,(url,result.text)
    result=client.post('/ai/documents/upload-async',headers=auth_headers,data={'source_id':'sample'},files={'file':('sample.pdf',make_pdf('text'),'application/pdf')})
    assert result.status_code==403
    assert client.post('/ai/Qwen3-qa',headers=auth_headers,json={'question':'What is time blocking?'}).status_code==503
    capabilities=client.get('/capabilities').json()
    assert capabilities=={'qwen_configured':False,'ai_enabled':True,'ai_requires_approval':True}

def test_atomic_quota_under_concurrent_calls(quota_redis):
    def attempt(index):
        try:
            with ai_budget.identity(1+index%2),ai_budget.paid_call():
                return True
        except HTTPException as error:
            assert error.status_code==429
            return False
    with ThreadPoolExecutor(max_workers=12) as executor:
        successes=list(executor.map(attempt,range(30)))
    assert sum(successes)==7
    redis,prefix=quota_redis
    assert redis.zcard(prefix+':ai:leases')==0

def test_failed_call_consumes_quota_and_releases_lease(quota_redis,monkeypatch):
    monkeypatch.setenv('AI_USER_DAILY_CALLS','1')
    with ai_budget.identity(1):
        with pytest.raises(RuntimeError),ai_budget.paid_call():
            raise RuntimeError('upstream failed')
        with pytest.raises(HTTPException) as error,ai_budget.paid_call():
            pytest.fail('Quota should be exhausted')
        assert error.value.status_code==429
    redis,prefix=quota_redis
    assert redis.zcard(prefix+':ai:leases')==0

def test_concurrency_limit_does_not_consume_rejected_call(quota_redis,monkeypatch):
    monkeypatch.setenv('AI_MAX_CONCURRENT','1')
    with ai_budget.identity(1),ai_budget.paid_call():
        with pytest.raises(HTTPException) as error,ai_budget.identity(2),ai_budget.paid_call():
            pytest.fail('Concurrent call should be blocked')
        assert error.value.status_code==429
    with ai_budget.identity(2),ai_budget.paid_call():
        pass

def test_redis_failure_prevents_upstream_call(quota_redis,monkeypatch):
    redis,_=quota_redis
    monkeypatch.setattr(redis,'eval',lambda *args: (_ for _ in ()).throw(RedisConnectionError()))
    observed=[]
    resource=SimpleNamespace(create=lambda **kw: observed.append(kw))
    wrapped=ai_budget.BudgetedClient(SimpleNamespace(responses=resource,embeddings=resource))
    with ai_budget.identity(1),pytest.raises(HTTPException) as error:
        wrapped.responses.create(model='unchanged',input='hello')
    assert error.value.status_code==503
    assert observed==[]

def test_model_output_limit_embeddings_and_stream_lifetime(quota_redis,monkeypatch):
    observed=[]
    def create(**kwargs):
        observed.append(kwargs)
        if kwargs.get('stream'):
            return iter_stream()
        return SimpleNamespace(output_text='answer')
    def iter_stream():
        yield 'first'
        yield 'second'
    resource=SimpleNamespace(create=create)
    client=ai_budget.BudgetedClient(SimpleNamespace(responses=resource,embeddings=resource))
    with ai_budget.identity(1):
        client.responses.create(model='unchanged',input='text',max_output_tokens=9999)
        client.embeddings.create(model='unchanged',input=['text'])
        stream=client.responses.create(model='unchanged',input='text',stream=True)
    assert observed[0]['max_output_tokens']==800
    assert 'max_output_tokens' not in observed[1]
    redis,prefix=quota_redis
    assert redis.zcard(prefix+':ai:leases')==1
    assert list(stream)==['first','second']
    assert redis.zcard(prefix+':ai:leases')==0

def test_upload_quota_and_queue_capacity(quota_redis,monkeypatch):
    monkeypatch.setenv('UPLOAD_USER_DAILY_LIMIT','1')
    ai_budget.reserve_document(1)
    with pytest.raises(HTTPException) as error:
        ai_budget.reserve_document(1)
    assert error.value.status_code==429
    monkeypatch.setattr(queue_config,'document_queue',SimpleNamespace(count=100))
    with pytest.raises(HTTPException) as error:
        ai_budget.reserve_document(2)
    assert error.value.status_code==429

def test_cached_agent_request_does_not_spend_quota(client,auth_headers,quota_redis,monkeypatch):
    user_id=client.get('/me',headers=auth_headers).json()['id']
    monkeypatch.setenv('AI_ALLOWED_USER_IDS',str(user_id))
    monkeypatch.setenv('AI_USER_DAILY_CALLS','1')
    monkeypatch.setattr(agent_memory,'generate_title',agent_memory.short_title)
    observed=[]
    def create(**kwargs):
        observed.append(kwargs)
        return reply('可以，先整理计划。')
    monkeypatch.setattr(llm.client.responses._resource,'create',create)
    request_id=str(uuid4())
    first=post_turn(client,auth_headers,'帮我理清计划',request_id=request_id)
    assert first.status_code==200,first.text
    replay=post_turn(client,auth_headers,'帮我理清计划',request_id=request_id)
    assert replay.status_code==200,replay.text
    assert replay.json()['replayed'] is True
    assert len(observed)==1

def test_stream_preserves_identity_and_releases_lease(client,auth_headers,quota_redis,monkeypatch):
    user_id=client.get('/me',headers=auth_headers).json()['id']
    monkeypatch.setenv('AI_ALLOWED_USER_IDS',str(user_id))
    def events(**kwargs):
        yield SimpleNamespace(type='response.output_text.delta',delta='hello')
    monkeypatch.setattr(llm.client.responses._resource,'create',events)
    response=client.post('/ai/stream',headers=auth_headers,json={'prompt':'hello'})
    assert response.status_code==200
    assert 'data: hello' in response.text
    assert 'event: done' in response.text
    redis,prefix=quota_redis
    assert redis.zcard(prefix+':ai:leases')==0

def test_pdf_original_retained_replaced_and_deleted_with_owner_check(client,auth_headers,monkeypatch,tmp_path):
    monkeypatch.setenv('UPLOAD_DIR',str(tmp_path))
    monkeypatch.setenv('RETAIN_UPLOADED_PDFS','true')
    monkeypatch.setattr(document_jobs,'engine',db_engine)
    vector=[1.0]+[0.0]*1535
    monkeypatch.setattr(ingestion.client.embeddings,'create',lambda **kw: SimpleNamespace(data=[SimpleNamespace(index=i,embedding=vector) for i,_ in enumerate(kw['input'])]))
    user_id=client.get('/me',headers=auth_headers).json()['id']
    other=register_and_login(client,'another','another@example.com','test-password')
    pdf=make_pdf('Private document text.')
    old=save_pdf(pdf)
    document_jobs.process_pdf_job(old[:-4],'my-source',user_id,'notes.pdf')
    assert file_path(old).exists()
    new=save_pdf(pdf)
    with Session(db_engine) as db:
        ingestion.index_pdf_document('my-source',pdf,user_id,db,filename='new.pdf',storage_key=new)
        collect_deleted_files(db)
    assert not file_path(old).exists()
    assert file_path(new).exists()
    document,=client.get('/ai/documents',headers=auth_headers).json()
    assert client.delete(f"/ai/documents/{document['id']}",headers=other).status_code==404
    assert file_path(new).exists()
    assert client.delete(f"/ai/documents/{document['id']}",headers=auth_headers).status_code==204
    with Session(db_engine) as db:
        collect_deleted_files(db)
        assert db.scalar(select(func.count()).select_from(StoredFileDeletion))==0
    assert not file_path(new).exists()

def test_file_gc_does_not_delete_live_reference(client,auth_headers,monkeypatch,tmp_path):
    monkeypatch.setenv('UPLOAD_DIR',str(tmp_path))
    key=save_pdf(b'%PDF-live')
    user_id=client.get('/me',headers=auth_headers).json()['id']
    with Session(db_engine) as db:
        db.add(Document(owner_id=user_id,source_id='live',storage_key=key))
        db.commit()
        queue_deletion(db,key)
        db.commit()
        collect_deleted_files(db)
    assert file_path(key).exists()

def test_file_gc_retries_io_failure(client,monkeypatch,tmp_path):
    monkeypatch.setenv('UPLOAD_DIR',str(tmp_path))
    key=save_pdf(b'%PDF-delete')
    from pathlib import Path
    with Session(db_engine) as db:
        queue_deletion(db,key)
        db.commit()
        with monkeypatch.context() as context:
            context.setattr(Path,'unlink',lambda *args,**kw: (_ for _ in ()).throw(OSError('temporary')))
            collect_deleted_files(db)
        assert db.get(StoredFileDeletion,key) is not None
        collect_deleted_files(db)
        assert db.get(StoredFileDeletion,key) is None
    assert not file_path(key).exists()

def test_worker_keeps_file_when_indexing_fails(monkeypatch,tmp_path):
    monkeypatch.setenv('UPLOAD_DIR',str(tmp_path))
    key=save_pdf(b'%PDF-retry')
    monkeypatch.setattr(document_jobs,'index_pdf_document',lambda **kwargs: (_ for _ in ()).throw(RuntimeError('unconfirmed')))
    with pytest.raises(RuntimeError):
        document_jobs.process_pdf_job(key[:-4],'retry',1,'notes.pdf')
    assert file_path(key).exists()

@pytest.mark.parametrize('key',['../secret.pdf','/etc/passwd','hello.pdf','a'*32+'.pdf/evil'])
def test_storage_keys_reject_traversal(key):
    with pytest.raises(ValueError):
        file_path(key)
