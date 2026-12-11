"""Session persistence, authentication and reset regressions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from app.core import auth
from app.core.config import settings
from app.core.session_errors import SessionError, SessionInvalid, SessionStoreUnavailable, session_error_response
from app.core.token_store import SecurityTokenStore
from app.schemas.chat import ChatResetRequest
from app.services.session import SessionService
from app.api.v1 import chat
from tests.redis_fake import RedisFake


def store(redis=None):
    instance = SessionService.__new__(SessionService)
    instance._redis_client = redis
    instance._memory_store = {}
    return instance


@pytest.mark.parametrize("redis", [False, True])
def test_other_request_can_save_while_first_request_is_processing(redis):
    service = store(RedisFake() if redis else None)
    processing, finish = Event(), Event()
    def first_request():
        service.add_message("same", "user", "first")
        processing.set()
        assert finish.wait(3)
        service.add_message("same", "assistant", "answer")
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(first_request)
        try:
            assert processing.wait(3)
            service.add_message("same", "user", "second")
            service.add_message("other", "user", "independent")
        finally:
            finish.set()
        first.result(timeout=3)
    assert [m.content for m in service.get_session("same").messages] == ["first", "second", "answer"]


@pytest.mark.parametrize("redis", [False, True])
def test_snapshot_save_uses_last_write_without_revision_checks(redis):
    service = store(RedisFake() if redis else None)
    service.add_message("same", "user", "original")
    snapshot = service.get_session("same")
    service.add_message("same", "assistant", "new")
    snapshot.current_intent = "overview"
    service.save_session(snapshot)
    assert service.get_session("same").current_intent == "overview"
    assert [m.content for m in service.get_session("same").messages] == ["original"]
    assert "storage_revision" not in snapshot.model_dump()
    assert "storage_generation" not in snapshot.model_dump()


def test_phone_indexes_update_reset_and_preserve_another_sessions_index():
    redis = RedisFake()
    service = store(redis)
    service.set_user_profile("contact", {"phone": "0901234567"})
    service.update_verified_phone("contact", "0912345678")
    assert redis.get("rentzy:phone_index:0901234567") is None
    assert service.get_session_by_phone("0912345678").session_id == "contact"
    service.set_user_profile("other", {"phone": "0923456789"})
    with pytest.raises(ValueError):
        service.update_verified_phone("other", "0912345678")
    redis.set("rentzy:phone_index:0912345678", "replacement")
    service.clear_session("contact")
    assert redis.get("rentzy:phone_index:0912345678") == "replacement"
    assert not redis.hgetall("rentzy:session:contact")
    service.clear_session("other")
    assert redis.get("rentzy:phone_index:0923456789") is None


@pytest.mark.parametrize("operation", ["read", "save", "clear"])
def test_redis_failure_stays_503_without_memory_fallback(monkeypatch, operation):
    redis = RedisFake()
    service = store(redis)
    snapshot = service.get_session("same")
    def fail(*args, **kwargs):
        raise ConnectionError("offline")
    monkeypatch.setattr(redis, "pipeline" if operation == "save" else "hgetall", fail)
    with pytest.raises(SessionStoreUnavailable):
        if operation == "read":
            service.get_session("same")
        elif operation == "save":
            service.save_session(snapshot)
        else:
            service.clear_session("same")
    assert service._memory_store == {}


def test_typed_error_has_stable_wire_shape():
    app = FastAPI()
    app.add_exception_handler(SessionError, session_error_response)
    @app.get("/unavailable")
    def unavailable():
        raise SessionStoreUnavailable()
    result = TestClient(app).get("/unavailable")
    assert result.status_code == 503
    assert result.json() == {"code": "session_store_unavailable", "detail": SessionStoreUnavailable.message}


def test_security_outage_is_not_an_invalid_token(monkeypatch):
    tokens = SecurityTokenStore()
    monkeypatch.setattr(auth, "security_token_store", tokens)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SESSION_AUTH_ENFORCED", True)
    monkeypatch.setattr(tokens, "_client", lambda: None)
    with pytest.raises(SessionStoreUnavailable):
        auth.require_session_access("same", "valid-looking-token")
    with pytest.raises(SessionInvalid):
        auth.require_session_access("same", None)
    monkeypatch.setattr(tokens, "_client", lambda: RedisFake())
    with pytest.raises(SessionInvalid):
        auth.require_session_access("same", "missing")

def test_development_redis_outage_and_cooldown_do_not_become_401(monkeypatch):
    tokens = SecurityTokenStore()
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(auth, "security_token_store", tokens)
    def fail(key):
        raise ConnectionError("offline")
    from types import SimpleNamespace
    bad = SimpleNamespace(get=fail)
    monkeypatch.setattr(tokens, "_client", lambda: None if tokens._redis_checked else bad)
    for _ in range(2):
        with pytest.raises(SessionStoreUnavailable):
            auth.validate_session_token("same", "existing-shared-token")

def test_reset_keeps_final_consultation_snapshot_before_clearing(monkeypatch):
    service = store()
    monkeypatch.setattr(settings, "SESSION_AUTH_ENFORCED", False)
    monkeypatch.setattr(chat, "session_service", service)
    monkeypatch.setattr(chat, "can_capture_consultation", lambda sid: True)
    service.set_user_profile("old", {"phone": "0901234567"})
    service.mark_consultation_requested("old")
    service.add_message("old", "user", "last question")
    snapshots = []
    def enqueue(sid, *, final):
        snapshots.append((service.get_session(sid).messages[-1].content, final))
    monkeypatch.setattr(chat, "enqueue_update", enqueue)
    result = chat.reset_chat_session(ChatResetRequest(session_id="old"), None)
    assert snapshots == [("last question", True)]
    assert result.session_id != "old"
    assert not service.get_session("old").messages


def test_session_persists_assistant_segments_across_redis_reload():
    redis = RedisFake()
    service = store(redis)
    service.add_message("seg-sid", role="user", content="Tin 1")
    service.add_message("seg-sid", role="user", content="Tin 2")
    service.add_message(
        "seg-sid",
        role="assistant",
        content="Đoạn 1\n\nĐoạn 2",
        intent="general",
        segments=["Đoạn 1", "Đoạn 2"],
    )

    reloaded = store(redis).get_session("seg-sid")
    assert [(m.role, m.content) for m in reloaded.messages] == [
        ("user", "Tin 1"),
        ("user", "Tin 2"),
        ("assistant", "Đoạn 1\n\nĐoạn 2"),
    ]
    assert reloaded.messages[2].segments == ["Đoạn 1", "Đoạn 2"]


def test_session_persists_and_migrates_shown_knowledge_assets():
    redis = RedisFake()
    service = store(redis)
    service.record_shown_knowledge_assets(
        "guest-media",
        [{"document_id": "d1", "document_title": "Gói ưu đãi", "asset_urls": ["/api/v1/knowledge/assets/a1"]}],
        topics=["membership_info"],
    )
    reloaded = store(redis).get_session("guest-media")
    assert len(reloaded.shown_knowledge_assets) == 1
    assert reloaded.shown_knowledge_assets[0]["asset_url"] == "/api/v1/knowledge/assets/a1"
    assert reloaded.shown_knowledge_assets[0]["topic"] == "membership_info"

    merged = service.migrate_session("guest-media", "known-media")
    assert [entry["asset_url"] for entry in merged.shown_knowledge_assets] == ["/api/v1/knowledge/assets/a1"]
