"""Shared quota limiter for Gemini embedding calls.

Redis provides a process-independent fixed-window guard in production. A local
sliding-window fallback preserves the same safety property for development.
"""

from __future__ import annotations

from collections import deque
import logging
from threading import Lock
import time
from typing import Deque, Optional, Tuple
import uuid

from redis import Redis

from app.core.config import settings


logger = logging.getLogger(__name__)


_ACQUIRE_SCRIPT = """
local now_ms = tonumber(ARGV[1])
local cutoff_ms = now_ms - 60000
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', cutoff_ms)
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', cutoff_ms)

local global_count = redis.call('ZCARD', KEYS[1])
local background_count = redis.call('ZCARD', KEYS[2])
local global_limit = tonumber(ARGV[2])
local background_limit = tonumber(ARGV[3])
local is_background = tonumber(ARGV[4])
local member = ARGV[5]

if global_count >= global_limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return {0, math.max(50, tonumber(oldest[2]) + 60000 - now_ms)}
end
if is_background == 1 and background_count >= background_limit then
  local oldest = redis.call('ZRANGE', KEYS[2], 0, 0, 'WITHSCORES')
  return {0, math.max(50, tonumber(oldest[2]) + 60000 - now_ms)}
end

redis.call('ZADD', KEYS[1], now_ms, member)
redis.call('EXPIRE', KEYS[1], 75)
if is_background == 1 then
  redis.call('ZADD', KEYS[2], now_ms, member)
  redis.call('EXPIRE', KEYS[2], 75)
end
return {1, 0}
"""


class EmbeddingRateLimiter:
    def __init__(self, redis_client: Optional[Redis] = None) -> None:
        self._redis = redis_client
        self._redis_checked = redis_client is not None
        self._local_lock = Lock()
        self._global_events: Deque[float] = deque()
        self._background_events: Deque[float] = deque()

    def _get_redis(self) -> Optional[Redis]:
        if self._redis_checked:
            return self._redis
        self._redis_checked = True
        try:
            if settings.REDIS_URL:
                client = Redis.from_url(
                    settings.REDIS_URL,
                    decode_responses=True,
                    socket_timeout=3,
                )
            elif settings.REDIS_HOST:
                client = Redis(
                    host=settings.REDIS_HOST,
                    port=settings.REDIS_PORT,
                    password=settings.REDIS_PASSWORD or None,
                    db=settings.REDIS_DB,
                    decode_responses=True,
                    socket_timeout=3,
                )
            else:
                return None
            client.ping()
            self._redis = client
        except Exception as exc:
            logger.warning("[EmbeddingRateLimiter] Redis unavailable; using local limiter: %s", exc)
            self._redis = None
        return self._redis

    @staticmethod
    def _limits() -> Tuple[int, int]:
        hard_limit = max(1, int(settings.GEMINI_EMBEDDING_RPM_LIMIT))
        global_limit = min(
            hard_limit,
            max(1, int(settings.GEMINI_EMBEDDING_EFFECTIVE_RPM)),
        )
        background_limit = min(
            global_limit,
            max(1, int(settings.GEMINI_EMBEDDING_BACKGROUND_RPM)),
        )
        return global_limit, background_limit

    def _try_redis(self, *, background: bool) -> Tuple[bool, float]:
        client = self._get_redis()
        if client is None:
            return self._try_local(background=background)
        now_ms = int(time.time() * 1000)
        global_key = "rentzy:rate:gemini_embedding:global"
        background_key = "rentzy:rate:gemini_embedding:background"
        global_limit, background_limit = self._limits()
        member = f"{now_ms}:{uuid.uuid4().hex}"
        try:
            result = client.eval(
                _ACQUIRE_SCRIPT,
                2,
                global_key,
                background_key,
                now_ms,
                global_limit,
                background_limit,
                1 if background else 0,
                member,
            )
            allowed = bool(int(result[0]))
            retry_after = max(0.05, float(result[1] or 50) / 1000.0)
            return allowed, retry_after
        except Exception as exc:
            logger.warning("[EmbeddingRateLimiter] Redis limiter failed; using local limiter: %s", exc)
            self._redis = None
            return self._try_local(background=background)

    def _try_local(self, *, background: bool) -> Tuple[bool, float]:
        now = time.monotonic()
        cutoff = now - 60.0
        global_limit, background_limit = self._limits()
        with self._local_lock:
            while self._global_events and self._global_events[0] <= cutoff:
                self._global_events.popleft()
            while self._background_events and self._background_events[0] <= cutoff:
                self._background_events.popleft()
            if len(self._global_events) >= global_limit:
                return False, max(0.05, 60.0 - (now - self._global_events[0]))
            if background and len(self._background_events) >= background_limit:
                return False, max(0.05, 60.0 - (now - self._background_events[0]))
            self._global_events.append(now)
            if background:
                self._background_events.append(now)
            return True, 0.0

    def acquire(self, *, priority: str = "online", max_wait_seconds: Optional[float] = None) -> None:
        background = priority != "online"
        max_wait = (
            float(max_wait_seconds)
            if max_wait_seconds is not None
            else float(settings.GEMINI_EMBEDDING_RATE_MAX_WAIT_SECONDS)
        )
        started = time.monotonic()
        while True:
            allowed, retry_after = self._try_redis(background=background)
            if allowed:
                return
            elapsed = time.monotonic() - started
            if elapsed + retry_after > max_wait:
                raise TimeoutError(
                    f"Gemini embedding quota wait exceeded {max_wait:.1f}s for priority={priority}"
                )
            time.sleep(min(max(0.05, retry_after), 1.0))


embedding_rate_limiter = EmbeddingRateLimiter()
