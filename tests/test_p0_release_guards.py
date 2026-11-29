import logging

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core import auth
from app.core.config import Settings
from app.core.observability import JsonLogFormatter, RequestObservabilityMiddleware
from app.schemas.chat import ChatResponse
from app.services import reply_writer


def production_settings(**overrides):
    values = {
        "ENVIRONMENT": "production",
        "DEBUG": False,
        "SESSION_AUTH_ENFORCED": True,
        "ADMIN_PASSWORD": "a-valid-production-secret-123",
        "CORS_ALLOWED_ORIGINS": "https://rentzy.vn",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_production_rejects_disabled_session_auth():
    with pytest.raises(ValueError, match="SESSION_AUTH_ENFORCED must be true"):
        production_settings(SESSION_AUTH_ENFORCED=False)


def test_production_accepts_enabled_session_auth():
    assert production_settings().SESSION_AUTH_ENFORCED is True


def test_session_token_cannot_be_used_for_another_session(monkeypatch):
    monkeypatch.setattr(auth.settings, "SESSION_AUTH_ENFORCED", True)
    monkeypatch.setattr(auth, "validate_session_token", lambda session_id, token: False)
    with pytest.raises(HTTPException) as error:
        auth.require_session_access("chat-other", "token-for-chat-original")
    assert error.value.status_code == 401


def test_chat_response_rejects_empty_reply():
    with pytest.raises(ValidationError):
        ChatResponse(
            session_id="chat-test",
            intent="support",
            intent_title="Hỗ trợ",
            confidence=1.0,
            reply_message="",
        )


def test_node_writer_failure_returns_safe_non_authoritative_fallback(monkeypatch):
    monkeypatch.setattr(
        reply_writer,
        "write_reply",
        lambda *args, **kwargs: (_ for _ in ()).throw(reply_writer.ReplyWriterError("model_unavailable")),
    )
    result = reply_writer.render_node_evidence(
        {"message": "Còn hàng không?"},
        {"reply_evidence": {"kind": "service_status", "status": "unknown"}},
        agent="general",
    )
    assert result["reply_message"] == reply_writer.SAFE_REPLY_FALLBACK
    assert result["reply_error"] == "reply_generation_failed"
    assert "còn hàng" not in result["reply_message"].lower()


def test_json_log_formatter_does_not_add_request_headers_or_body():
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "request_completed", (), None)
    record.request_id = "request-safe"
    record.method = "POST"
    record.route = "/api/v1/chat"
    record.status = 200
    rendered = JsonLogFormatter().format(record)
    assert "request-safe" in rendered
    assert "authorization" not in rendered.lower()
    assert "session-token" not in rendered.lower()


def test_request_middleware_returns_safe_request_id():
    probe = FastAPI()
    probe.add_middleware(RequestObservabilityMiddleware)

    @probe.get("/probe")
    def read_probe():
        return {"ok": True}

    client = TestClient(probe)
    accepted = client.get("/probe", headers={"X-Request-ID": "local-test-123"})
    rejected = client.get("/probe", headers={"X-Request-ID": "bad/request-id"})
    assert accepted.headers["X-Request-ID"] == "local-test-123"
    assert rejected.headers["X-Request-ID"] != "bad/request-id"
    assert len(rejected.headers["X-Request-ID"]) == 32


def test_metrics_endpoint_has_p0_request_series():
    from app.api.v1.health import metrics

    response = metrics()
    payload = response.body.decode("utf-8")
    assert "rentzy_http_requests_total" in payload
    assert "rentzy_http_request_duration_seconds" in payload
    assert "rentzy_application_failures_total" in payload


def test_root_metrics_route_is_available():
    from app.main import app

    response = TestClient(app).get("/metrics")
    assert response.status_code == 200
    assert "rentzy_http_requests_total" in response.text
    assert response.headers.get("X-Request-ID")
