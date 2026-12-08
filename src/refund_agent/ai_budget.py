"""Server-owned identity and atomic Redis quotas around every paid SDK call."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import os
import json
import sys
from time import time
from uuid import uuid4

from fastapi import HTTPException
from redis.exceptions import RedisError
from ai_task_manager.production import enabled, limit, production
from ai_task_manager import circuit_breaker

_user = ContextVar('paid_ai_user', default=None)

# Counters are conservative: failed upstream calls consume quota too. No refund
# race permits parallel requests to exceed the ceiling. Expired leases recover
# capacity after a killed process. Redis must be private and persistent.
ACQUIRE = """
local t = tonumber(ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[4], '-inf', t)
for i=1,3 do
  if tonumber(redis.call('GET',KEYS[i]) or '0') >= tonumber(ARGV[i+1]) then return 0 end
end
if redis.call('ZCARD',KEYS[4]) >= tonumber(ARGV[5]) then return -1 end
for i=1,3 do redis.call('INCR',KEYS[i]); redis.call('EXPIRE',KEYS[i],172800) end
redis.call('ZADD',KEYS[4],t+180,ARGV[6]); redis.call('EXPIRE',KEYS[4],3600)
return 1
"""
UPLOAD = """
for i=1,2 do
  if tonumber(redis.call('GET',KEYS[i]) or '0') >= tonumber(ARGV[i]) then return 0 end
end
for i=1,2 do redis.call('INCR',KEYS[i]); redis.call('EXPIRE',KEYS[i],172800) end
return 1
"""

def authorize(user_id: int) -> None:
    if not production():
        return
    if not enabled('AI_ENABLED', True):
        raise HTTPException(503, 'AI is disabled')
    allowed = {value.strip() for value in os.getenv('AI_ALLOWED_USER_IDS', '').split(',')}
    if str(user_id) not in allowed:
        raise HTTPException(403, 'AI access requires approval')

@contextmanager
def identity(user_id: int):
    authorize(user_id)
    token = _user.set(user_id)
    try:
        yield
    finally:
        _user.reset(token)

def ai_endpoint(function):
    # FastAPI supplies current_user; never accept an identity from request JSON.
    @wraps(function)
    def wrapped(*args, **kwargs):
        with identity(kwargs['current_user'].id):
            return function(*args, **kwargs)
    return wrapped

@contextmanager
def paid_call():
    if not production():
        yield
        return
    user_id = _user.get()
    if user_id is None:
        raise HTTPException(503, 'AI identity is unavailable')
    authorize(user_id)
    from ai_task_manager.queue_config import redis_connection
    now = time()
    day = datetime.now(timezone.utc).strftime('%Y%m%d')
    prefix = os.getenv('AI_REDIS_NAMESPACE', 'next-item')
    keys = [f'{prefix}:ai:day:{day}:u:{user_id}', f'{prefix}:ai:day:{day}:global', f'{prefix}:ai:minute:{int(now//60)}:u:{user_id}', f'{prefix}:ai:leases']
    lease = uuid4().hex
    try:
        result = redis_connection.eval(ACQUIRE, 4, *keys, now,
            limit('AI_USER_DAILY_CALLS',40), limit('AI_GLOBAL_DAILY_CALLS',200),
            limit('AI_USER_MINUTE_CALLS',10), limit('AI_MAX_CONCURRENT',3), lease)
    except RedisError:
        raise HTTPException(503, 'AI quota service is unavailable') from None
    if result != 1:
        raise HTTPException(429, 'AI quota or concurrency limit reached', headers={'Retry-After':'60'})
    try:
        yield
    finally:
        try:
            redis_connection.zrem(keys[3], lease)
        except RedisError:
            pass  # The lease expires; new paid calls still fail closed.

def reserve_document(user_id: int) -> None:
    if not production():
        return
    authorize(user_id)
    from ai_task_manager.queue_config import document_queue, redis_connection
    day = datetime.now(timezone.utc).strftime('%Y%m%d')
    try:
        if document_queue.count >= limit('UPLOAD_QUEUE_LIMIT',10):
            raise HTTPException(429, 'Document queue is full')
        prefix = os.getenv('AI_REDIS_NAMESPACE', 'next-item')
        result = redis_connection.eval(UPLOAD, 2, f'{prefix}:upload:{day}:u:{user_id}', f'{prefix}:upload:{day}:global',
            limit('UPLOAD_USER_DAILY_LIMIT',5), limit('UPLOAD_GLOBAL_DAILY_LIMIT',20))
    except RedisError:
        raise HTTPException(503, 'AI quota service is unavailable') from None
    if result != 1:
        raise HTTPException(429, 'Document upload quota reached', headers={'Retry-After':'3600'})

class _Stream:
    def __init__(self, stream, lease):
        self.stream, self.lease, self.closed = stream, lease, False
        self.finished = False

    def __iter__(self):
        try:
            yield from self.stream
            self.finished = True
        finally:
            self.close(sys.exc_info())

    def close(self, error=None):
        if not self.closed:
            self.closed = True
            if error is None:
                error = (None, None, None) if self.finished else (GeneratorExit, GeneratorExit(), None)
            try:
                self.stream.close()
            except BaseException:
                self.lease.__exit__(*sys.exc_info())
                raise
            else:
                self.lease.__exit__(*error)

class _Resource:
    def __init__(self, resource, embedding=False):
        self._resource = resource
        self._embedding = embedding
        self._breaker = circuit_breaker.openai_embeddings if embedding else circuit_breaker.openai_generation

    def __getattr__(self, name):
        return getattr(self._resource, name)

    def create(self, **kwargs):
        return self._call('create', kwargs)

    def parse(self, **kwargs):
        return self._call('parse', kwargs)

    def _call(self, name, kwargs):
        if production() and 'input' in kwargs:
            if len(json.dumps(kwargs['input'], ensure_ascii=False)) > 160_000:
                raise HTTPException(413, 'AI input is too large')
        if production() and not self._embedding:
            kwargs['max_output_tokens'] = min(kwargs.get('max_output_tokens', limit('AI_MAX_OUTPUT_TOKENS',800)), limit('AI_MAX_OUTPUT_TOKENS',800))
        lease = ExitStack()
        try:
            # One final SDK result is counted once, after its existing internal retries.
            # Keep the guard through stream consumption, not just HTTP header arrival.
            lease.enter_context(self._breaker.protect())
            lease.enter_context(paid_call())
            result = getattr(self._resource,name)(**kwargs)
        except BaseException:
            lease.__exit__(*sys.exc_info())
            raise
        if kwargs.get('stream'):
            return _Stream(result, lease)
        lease.__exit__(None, None, None)
        return result

class BudgetedClient:
    def __init__(self, client):
        self._client = client
        self.responses = _Resource(client.responses)
        self.embeddings = _Resource(client.embeddings, embedding=True)

    def with_options(self, **kwargs):
        if production():
            kwargs['max_retries'] = 0
        return BudgetedClient(self._client.with_options(**kwargs))

    def __getattr__(self, name):
        return getattr(self._client, name)
