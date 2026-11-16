"""Opaque, revocable security tokens backed by Redis in production."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from typing import Dict, Optional, Tuple

from redis import Redis

from app.core.config import settings


class SecurityTokenStore:
    _ADMIN_ACTIVE_KEY = "rentzy:security:admin:active"
    def __init__(self) -> None:
        self._redis: Optional[Redis] = None
        self._redis_checked = False
        self._redis_retry_after = 0.0
        self._memory: Dict[str, Tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _client(self) -> Optional[Redis]:
        if self._redis is not None:
            return self._redis
        now = time.monotonic()
        if self._redis_checked and now < self._redis_retry_after:
            return None
        self._redis_checked = True
        try:
            client = Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                password=settings.REDIS_PASSWORD or None,
                db=settings.REDIS_DB,
                decode_responses=True,
                socket_timeout=3,
            )
            client.ping()
            self._redis = client
            self._redis_retry_after = 0.0
        except Exception:
            self._redis = None
            self._redis_retry_after = now + 5.0
        return self._redis

    def _mark_redis_failed(self) -> None:
        self._redis = None
        self._redis_checked = True
        self._redis_retry_after = time.monotonic() + 5.0

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _key(self, namespace: str, token: str) -> str:
        return f"rentzy:security:{namespace}:{self._digest(token)}"

    def issue(self, namespace: str, subject: str, ttl_seconds: int) -> str:
        token = secrets.token_urlsafe(32)
        key = self._key(namespace, token)
        client = self._client()
        if client is not None:
            try:
                client.setex(key, int(ttl_seconds), subject)
                return token
            except Exception:
                self._mark_redis_failed()
        if settings.is_production:
            raise RuntimeError("Redis is required for production security tokens")
        with self._lock:
            self._memory[key] = (subject, time.time() + int(ttl_seconds))
        return token

    def validate(self, namespace: str, token: Optional[str], subject: str) -> bool:
        value = self.resolve(namespace, token)
        return bool(value and secrets.compare_digest(value, str(subject)))

    def resolve(self, namespace: str, token: Optional[str]) -> Optional[str]:
        if not token:
            return None
        return self.resolve_digest(namespace, self._digest(token))

    def resolve_digest(self, namespace: str, digest: str) -> Optional[str]:
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            return None
        key = f"rentzy:security:{namespace}:{digest}"
        client = self._client()
        if client is not None:
            try:
                return client.get(key)
            except Exception:
                self._mark_redis_failed()
                return None
        if settings.is_production:
            return None
        with self._lock:
            entry = self._memory.get(key)
            if not entry:
                return None
            stored_subject, expires_at = entry
            if expires_at <= time.time():
                self._memory.pop(key, None)
                return None
            return stored_subject

    def consume(self, namespace: str, token: str) -> Optional[str]:
        """Atomically read and remove a short-lived one-time secret."""
        key = self._key(namespace, token)
        client = self._client()
        if client is not None:
            try:
                return client.getdel(key)
            except Exception:
                self._mark_redis_failed()
                return None
        if settings.is_production:
            return None
        with self._lock:
            entry = self._memory.pop(key, None)
            return entry[0] if entry and entry[1] > time.time() else None

    def revoke(self, namespace: str, token: Optional[str]) -> None:
        if not token:
            return
        key = self._key(namespace, token)
        client = self._client()
        if client is not None:
            try:
                client.delete(key)
            except Exception:
                self._mark_redis_failed()
        with self._lock:
            self._memory.pop(key, None)

    def claim_admin_session(self, token: str, idle_seconds: int) -> bool:
        """Atomically reserve the one active Admin slot across all workers."""
        digest = self._digest(token)
        client = self._client()
        if client is not None:
            try:
                return bool(client.set(self._ADMIN_ACTIVE_KEY, digest, nx=True, ex=int(idle_seconds)))
            except Exception:
                self._mark_redis_failed()
        if settings.is_production:
            raise RuntimeError("Redis is required for exclusive Admin sessions")
        with self._lock:
            entry = self._memory.get(self._ADMIN_ACTIVE_KEY)
            if entry and entry[1] > time.time():
                return False
            self._memory[self._ADMIN_ACTIVE_KEY] = (digest, time.time() + idle_seconds)
            return True

    def touch_admin_session(self, token: str, idle_seconds: int) -> bool:
        return self.touch_admin_session_digest(self._digest(token), idle_seconds)

    def touch_admin_session_digest(self, digest: str, idle_seconds: int) -> bool:
        client = self._client()
        if client is not None:
            try:
                return bool(client.eval(
                    "if redis.call('GET', KEYS[1]) == ARGV[1] then "
                    "return redis.call('EXPIRE', KEYS[1], ARGV[2]) else return 0 end",
                    1, self._ADMIN_ACTIVE_KEY, digest, int(idle_seconds),
                ))
            except Exception:
                self._mark_redis_failed()
        if settings.is_production:
            return False
        with self._lock:
            entry = self._memory.get(self._ADMIN_ACTIVE_KEY)
            if not entry or entry[1] <= time.time() or not secrets.compare_digest(entry[0], digest):
                return False
            self._memory[self._ADMIN_ACTIVE_KEY] = (digest, time.time() + idle_seconds)
            return True

    def release_admin_session(self, token: Optional[str]) -> None:
        if not token:
            return
        digest = self._digest(token)
        client = self._client()
        if client is not None:
            try:
                client.eval(
                    "if redis.call('GET', KEYS[1]) == ARGV[1] then "
                    "return redis.call('DEL', KEYS[1]) else return 0 end",
                    1, self._ADMIN_ACTIVE_KEY, digest,
                )
            except Exception:
                self._mark_redis_failed()
        with self._lock:
            entry = self._memory.get(self._ADMIN_ACTIVE_KEY)
            if entry and secrets.compare_digest(entry[0], digest):
                self._memory.pop(self._ADMIN_ACTIVE_KEY, None)

    def ready(self) -> bool:
        client = self._client()
        if client is None:
            return not settings.is_production
        try:
            return bool(client.ping())
        except Exception:
            self._mark_redis_failed()
            return False


security_token_store = SecurityTokenStore()
