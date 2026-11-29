"""PII-safe request logging and Prometheus metrics."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from prometheus_client import Counter, Histogram


_REQUEST_ID = contextvars.ContextVar("request_id", default="-")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

HTTP_REQUESTS = Counter(
    "rentzy_http_requests_total",
    "HTTP requests handled by the API.",
    ("method", "route", "status"),
)
HTTP_DURATION = Histogram(
    "rentzy_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ("method", "route"),
)
APPLICATION_FAILURES = Counter(
    "rentzy_application_failures_total",
    "Application failures grouped by bounded component and code.",
    ("component", "code"),
)


class JsonLogFormatter(logging.Formatter):
    """Serialize logs without inspecting request bodies, headers, or prompts."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None) or _REQUEST_ID.get(),
        }
        for field in ("method", "route", "status", "duration_ms", "error_code"):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    logging.getLogger("app").setLevel(level)


def record_failure(component: str, code: str) -> None:
    """Record only controlled labels; never pass exception text or user data."""
    safe_component = component if component in {"reply_writer", "tool", "request"} else "other"
    safe_code = code if re.fullmatch(r"[a-z0-9_]{1,64}", code or "") else "unknown"
    APPLICATION_FAILURES.labels(component=safe_component, code=safe_code).inc()


def _request_id(headers: list[tuple[bytes, bytes]]) -> str:
    for name, value in headers:
        if name.lower() == b"x-request-id":
            candidate = value.decode("ascii", errors="ignore").strip()
            if _SAFE_REQUEST_ID.fullmatch(candidate):
                return candidate
    return uuid.uuid4().hex


class RequestObservabilityMiddleware:
    """Pure ASGI middleware so streaming responses keep their normal behavior."""

    def __init__(self, app):
        self.app = app
        self.logger = logging.getLogger("app.http")

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request_id = _request_id(scope.get("headers") or [])
        token = _REQUEST_ID.set(request_id)
        method = str(scope.get("method") or "UNKNOWN")
        started = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message):
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status") or 500)
                headers = list(message.get("headers") or [])
                headers.append((b"x-request-id", request_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            record_failure("request", "unhandled_exception")
            raise
        finally:
            route_object = scope.get("route")
            route = str(getattr(route_object, "path", "unmatched"))
            duration = max(0.0, time.perf_counter() - started)
            HTTP_REQUESTS.labels(method=method, route=route, status=str(status_code)).inc()
            HTTP_DURATION.labels(method=method, route=route).observe(duration)
            self.logger.info(
                "request_completed",
                extra={
                    "request_id": request_id,
                    "method": method,
                    "route": route,
                    "status": status_code,
                    "duration_ms": round(duration * 1000, 2),
                },
            )
            _REQUEST_ID.reset(token)
