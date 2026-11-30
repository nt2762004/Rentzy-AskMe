"""PII-safe logging, agent traces, and Prometheus metrics."""

from __future__ import annotations

import contextvars
import hashlib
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
_TRACE_STEP = contextvars.ContextVar("agent_trace_step", default=0)
_TRACE_SESSION = contextvars.ContextVar("agent_trace_session", default="-")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_SAFE_TRACE_VALUE = re.compile(r"^[A-Za-z0-9_./:@+\-]{1,160}$")
_SAFE_ROUTE_VALUE = re.compile(r"^[A-Za-z0-9_./:{}+\-]{1,240}$")
_TURN_SEPARATOR = "==========================================="
_TRACE_FIELDS = (
    "stage", "step", "event", "session_ref", "from_agent", "to_agent",
    "agent", "writer", "intent", "sub_intent", "confidence", "reason",
    "classification_status", "task_index", "task_count", "mode", "tool",
    "source", "result_status", "response_code", "evidence", "references",
    "products", "reply_chars", "message_chars", "has_image", "greeting",
    "compound", "duration_ms", "error_code", "call_id", "provider",
    "image_kb", "has_constraints", "match_type", "product_id",
    "candidates", "recommendations", "distance", "matched_regions",
)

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
TOOL_EXECUTIONS = Counter(
    "rentzy_tool_executions_total",
    "Backend tool executions grouped by bounded tool and status.",
    ("tool", "status"),
)
TOOL_DURATION = Histogram(
    "rentzy_tool_execution_duration_seconds",
    "Backend tool execution duration in seconds.",
    ("tool",),
)


def _safe_trace_value(value: Any) -> Any:
    """Keep trace metadata bounded and prevent arbitrary user text in logs."""

    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple, set)):
        return [_safe_trace_value(item) for item in list(value)[:12]]
    text = str(value).strip()
    return text if _SAFE_TRACE_VALUE.fullmatch(text) else "redacted"


def _record_fields(record: logging.LogRecord) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name in _TRACE_FIELDS:
        value = getattr(record, name, None)
        if value is not None:
            fields[name] = _safe_trace_value(value)
    for name in ("method", "route", "status"):
        value = getattr(record, name, None)
        if value is not None:
            fields[name] = (
                str(value) if name == "route" and _SAFE_ROUTE_VALUE.fullmatch(str(value))
                else _safe_trace_value(value)
            )
    return fields


class JsonLogFormatter(logging.Formatter):
    """Machine-readable production logs with bounded structured metadata."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None) or _REQUEST_ID.get(),
        }
        payload.update(_record_fields(record))
        if record.exc_info:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False, default=str)


class PrettyLogFormatter(logging.Formatter):
    """Compact local trace optimized for following agent decisions."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created).strftime("%H:%M:%S.%f")[:-3]
        level = record.levelname.ljust(7)
        request_id = str(getattr(record, "request_id", None) or _REQUEST_ID.get())[:8]
        fields = _record_fields(record)
        stage = fields.pop("stage", None)
        step = fields.pop("step", None)
        event = fields.pop("event", None)
        if event == "turn_separator":
            return f"\n{_TURN_SEPARATOR}\n"
        if stage:
            marker = f"{request_id} #{int(step or 0):02d}"
            message = f"[{str(stage).upper()}] " + str(event or record.getMessage())
        elif "method" in fields:
            marker = f"HTTP {request_id}"
            message = record.getMessage()
        else:
            marker = record.name.removeprefix("app.")
            message = record.getMessage().replace("\n", " ")
        details = " | ".join(
            f"{name}={json.dumps(value, ensure_ascii=False) if isinstance(value, list) else str(value).lower() if isinstance(value, bool) else value}"
            for name, value in fields.items()
        )
        suffix = f" | {details}" if details else ""
        if record.exc_info:
            suffix += f" | exception={record.exc_info[0].__name__}"
        return f"{timestamp} {level} [{marker}] {message}{suffix}"


def configure_logging(
    level: int | str = logging.INFO,
    *,
    format_name: str = "auto",
    environment: str = "development",
) -> None:
    selected = str(format_name or "auto").strip().lower()
    if selected == "auto":
        selected = "json" if str(environment).strip().lower() == "production" else "pretty"
    formatter: logging.Formatter = JsonLogFormatter() if selected == "json" else PrettyLogFormatter()
    normalized_level = (
        getattr(logging, str(level).strip().upper(), logging.INFO)
        if isinstance(level, str) else level
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    logging.basicConfig(level=normalized_level, handlers=[handler], force=True)
    logging.getLogger("app").setLevel(normalized_level)


def set_trace_session(session_id: str) -> None:
    """Attach a stable, non-reversible session reference to this request."""

    value = str(session_id or "-")
    if value == "-":
        _TRACE_SESSION.set(value)
        return
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:10]
    _TRACE_SESSION.set(f"s:{digest}")


def log_agent_event(
    logger: logging.Logger,
    stage: str,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    """Emit one bounded decision event without prompts, messages, or tool arguments."""

    if str(stage).lower() == "inbound":
        logger.info(_TURN_SEPARATOR, extra={"event": "turn_separator"})

    step = _TRACE_STEP.get() + 1
    _TRACE_STEP.set(step)
    safe_extra = {
        name: _safe_trace_value(value)
        for name, value in fields.items()
        if name in _TRACE_FIELDS and name not in {"stage", "step", "event"}
    }
    safe_extra.update({
        "stage": str(stage).lower(),
        "step": step,
        "event": _safe_trace_value(event),
        "session_ref": _TRACE_SESSION.get(),
    })
    logger.log(level, event, extra=safe_extra)


def record_failure(component: str, code: str) -> None:
    """Record only controlled labels; never pass exception text or user data."""

    safe_component = component if component in {"reply_writer", "tool", "request"} else "other"
    safe_code = code if re.fullmatch(r"[a-z0-9_]{1,64}", code or "") else "unknown"
    APPLICATION_FAILURES.labels(component=safe_component, code=safe_code).inc()


def record_tool_execution(tool: str, status: str, duration_seconds: float) -> None:
    """Record bounded labels only; tool arguments and user data are excluded."""

    safe_tool = tool if re.fullmatch(r"[a-z0-9_]{1,80}", tool or "") else "unknown"
    safe_status = status if status in {
        "success", "requires_information", "rejected", "service_unavailable", "failed"
    } else "failed"
    TOOL_EXECUTIONS.labels(tool=safe_tool, status=safe_status).inc()
    TOOL_DURATION.labels(tool=safe_tool).observe(max(0.0, duration_seconds))


def _request_id(headers: list[tuple[bytes, bytes]]) -> str:
    for name, value in headers:
        if name.lower() == b"x-request-id":
            candidate = value.decode("ascii", errors="ignore").strip()
            if _SAFE_REQUEST_ID.fullmatch(candidate):
                return candidate
    return uuid.uuid4().hex


def _is_noisy_success(route: str, status_code: int) -> bool:
    if status_code >= 400:
        return False
    return route in {"/ready", "/health", "/metrics"} or route.startswith("/static")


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
        request_token = _REQUEST_ID.set(request_id)
        step_token = _TRACE_STEP.set(0)
        session_token = _TRACE_SESSION.set("-")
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
            if not _is_noisy_success(route, status_code):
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
            _TRACE_SESSION.reset(session_token)
            _TRACE_STEP.reset(step_token)
            _REQUEST_ID.reset(request_token)
