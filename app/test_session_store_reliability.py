"""A production session must never silently move to process-local memory."""

import pytest
from fastapi import HTTPException

from app.api.v1 import chat as chat_api
from app.schemas.chat import ChatContactRequest, SessionState
from app.services.session import SessionService, SessionStoreUnavailable
from app.services import session as session_module


class FailingRedis:
    def hgetall(self, _key):
        raise ConnectionError("redis unavailable")

    def hset(self, _key, *, mapping):
        raise ConnectionError("redis unavailable")


def test_production_read_failure_does_not_create_empty_session(monkeypatch):
    monkeypatch.setattr(session_module.settings, "ENVIRONMENT", "production")
    store = SessionService.__new__(SessionService)
    store._redis_client = FailingRedis()
    store._memory_store = {}

    with pytest.raises(SessionStoreUnavailable):
        store.get_session("chat_existing")
    assert store._memory_store == {}


def test_production_write_failure_does_not_report_persisted_session(monkeypatch):
    monkeypatch.setattr(session_module.settings, "ENVIRONMENT", "production")
    store = SessionService.__new__(SessionService)
    store._redis_client = FailingRedis()
    store._memory_store = {}

    with pytest.raises(SessionStoreUnavailable):
        store.save_session(SessionState(session_id="chat_existing"))
    assert store._memory_store == {}


def test_contact_reports_session_outage_as_retryable(monkeypatch):
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api, "can_capture_consultation", lambda *_: (_ for _ in ()).throw(SessionStoreUnavailable()))

    with pytest.raises(HTTPException) as error:
        chat_api.submit_visual_contact(ChatContactRequest(session_id="chat_existing", phone="0901234567"), "token")
    assert error.value.status_code == 503
