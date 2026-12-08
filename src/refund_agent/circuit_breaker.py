"""Process-local service isolation; no retries, persistence or background work."""
from contextlib import contextmanager
import logging
from math import ceil
from threading import Lock
from time import monotonic

import httpx
import openai

logger = logging.getLogger(__name__)
UNAVAILABLE_MESSAGE = "The model or search service is temporarily unavailable. Please try again later."


class CircuitOpenError(Exception):
    code = "CIRCUIT_OPEN"

    def __init__(self, service: str, retry_after: int):
        super().__init__(UNAVAILABLE_MESSAGE)
        self.service = service
        self.retry_after = retry_after


def _service_failure(error: BaseException) -> bool:
    if isinstance(error, (openai.APIConnectionError, httpx.TimeoutException,
                          httpx.NetworkError, httpx.RemoteProtocolError)):
        return True
    if isinstance(error, openai.APIStatusError):
        return 500 <= error.status_code < 600
    if isinstance(error, httpx.HTTPStatusError):
        return 500 <= error.response.status_code < 600
    return False  # Includes HTTP 429, local validation, authorization and cancellation.


class CircuitBreaker:
    def __init__(self, service: str, failure_threshold: int = 3, recovery_timeout: float = 30):
        if failure_threshold < 1 or recovery_timeout <= 0:
            raise ValueError("Circuit breaker limits must be positive")
        self.service = service
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._state = "CLOSED"
        self._failures = 0
        self._opened_at = 0.0
        self._generation = 0
        self._lock = Lock()

    @property
    def state(self):
        with self._lock:
            return self._state

    @property
    def failure_count(self):
        with self._lock:
            return self._failures

    def _transition(self, state, category):
        previous = self._state
        self._state = state
        self._generation += 1
        logger.info("circuit service=%s transition=%s->%s category=%s failures=%s",
                    self.service, previous, state, category, self._failures)

    def _enter(self):
        with self._lock:
            now = monotonic()
            if self._state == "HALF_OPEN":
                raise CircuitOpenError(self.service, max(1, ceil(self.recovery_timeout)))
            if self._state == "OPEN":
                remaining = self.recovery_timeout - (now - self._opened_at)
                if remaining > 0:
                    raise CircuitOpenError(self.service, max(1, ceil(remaining)))
                # This transition reserves the sole probe while still holding the lock.
                self._transition("HALF_OPEN", "cooldown_elapsed")
            return self._generation

    def _finish(self, generation, error):
        with self._lock:
            # A request admitted before OPEN must not reset a newer circuit/probe.
            if generation != self._generation:
                return
            qualifying = error is not None and _service_failure(error)
            if self._state == "HALF_OPEN":
                if error is None:
                    self._failures = 0
                    self._transition("CLOSED", "probe_succeeded")
                else:
                    self._failures += int(qualifying)
                    self._opened_at = monotonic()
                    # Ignored errors/cancellation do not prove recovery or increment failures.
                    self._transition("OPEN", "service_failure" if qualifying else "probe_inconclusive")
            elif qualifying:
                self._failures += 1
                if self._failures >= self.failure_threshold:
                    self._opened_at = monotonic()
                    self._transition("OPEN", "service_failure")
            elif error is None:
                self._failures = 0

    @contextmanager
    def protect(self):
        generation = self._enter()
        try:
            yield
        except BaseException as error:
            self._finish(generation, error)
            raise
        else:
            self._finish(generation, None)

    def call(self, function, *args, **kwargs):
        with self.protect():
            return function(*args, **kwargs)


openai_generation = CircuitBreaker("openai_generation")
openai_embeddings = CircuitBreaker("openai_embeddings")
qwen_inference = CircuitBreaker("qwen_inference")
tavily_search = CircuitBreaker("tavily_search")
