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
        if not token:
            return False
        key = self._key(namespace, token)
        client = self._client()
        if client is not None:
            try:
                value = client.get(key)
                return bool(value and secrets.compare_digest(str(value), str(subject)))
            except Exception:
                self._mark_redis_failed()
                return False
        if settings.is_production:
            return False
        with self._lock:
            entry = self._memory.get(key)
            if not entry:
                return False
            stored_subject, expires_at = entry
            if expires_at <= time.time():
                self._memory.pop(key, None)
                return False
            return secrets.compare_digest(stored_subject, str(subject))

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
