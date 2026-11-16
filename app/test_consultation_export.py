"""Focused regression checks for the consultation export outbox."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.consultation_export import ConsultationExport, utc_now
from app.models.document import Base
from app.services import consultation_export as service
from app.schemas.chat import ChatMessage, SessionState
from app.api.v1 import chat as chat_api
from app.schemas.chat import ChatContactRequest
from app.services.contact_capture import capture_contact
from fastapi import HTTPException
import pytest


def _db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(service, "SessionLocal", factory)
    return factory


def test_contact_required_before_export_and_same_file_updated(monkeypatch):
    factory = _db(monkeypatch)
    session = SessionState(
        session_id="chat_test",
        messages=[ChatMessage(role="user", content="Mẫu này còn size M không?")],
        visual_searches=[{"result_type": "no_confident_match", "products": [], "recommendations": []}],
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(service, "export_enabled", lambda: True)
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", None)
    calls = []
    monkeypatch.setattr(service, "_sync_drive", lambda row, content: calls.append((row.drive_file_id, content)) or "file-one")

    service.process_pending()
    assert calls == []
    service.enqueue_contact("chat_test", phone="0901234567", name=None, email=None)
    service.process_pending()
    assert calls[0][0] is None
    assert "0901234567" in calls[0][1]
    assert "Chưa xác nhận mẫu" in calls[0][1]

    session.messages.append(ChatMessage(role="user", content="Giá thuê bao nhiêu?"))
    service.enqueue_update("chat_test", final=True)
    service.process_pending()
    assert len(calls) == 2
    assert calls[1][0] == "file-one"
    with factory() as db:
        row = db.get(ConsultationExport, "chat_test")
        assert row.drive_file_id == "file-one"
        assert row.snapshot is None
        assert row.revision == row.synced_revision


def test_cleanup_removes_expired_record_after_drive_delete(monkeypatch):
    factory = _db(monkeypatch)
    monkeypatch.setattr(service, "export_enabled", lambda: True)
    with factory() as db:
        db.add(ConsultationExport(session_id="old", phone="0901234567", drive_file_id=None,
                                  last_activity_at=utc_now() - timedelta(days=91)))
        db.commit()
    service.cleanup_expired()
    with factory() as db:
        assert db.get(ConsultationExport, "old") is None


def test_retention_scrubs_contact_when_drive_disconnected(monkeypatch):
    factory = _db(monkeypatch)
    monkeypatch.setattr(service, "export_enabled", lambda: False)
    with factory() as db:
        db.add(ConsultationExport(session_id="old-file", phone="0901234567", name="Khách",
                                  email="a@example.com", drive_file_id="opaque-file-id",
                                  snapshot={"messages": [{"content": "private"}]},
                                  last_activity_at=utc_now() - timedelta(days=91)))
        db.commit()
    service.cleanup_expired()
    with factory() as db:
        row = db.get(ConsultationExport, "old-file")
        assert row.phone == "" and row.name is None and row.email is None
        assert row.snapshot is None and row.drive_file_id == "opaque-file-id"


def test_llm_input_removes_phone_email_and_known_name():
    snapshot = {"messages": [{"role": "user", "content": "Mình là Nguyễn An, số 0901234567, a@example.com. Hỏi size M."}]}
    safe = service._safe_messages(snapshot, "Nguyễn An")
    assert "0901234567" not in safe[0]["content"]
    assert "a@example.com" not in safe[0]["content"]
    assert "Nguyễn An" not in safe[0]["content"]
    assert "size M" in safe[0]["content"]


def test_contact_endpoint_rejects_wrong_session_token(monkeypatch):
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: False)
    request = ChatContactRequest(session_id="chat_other", phone="0901234567")
    with pytest.raises(HTTPException) as exc:
        chat_api.submit_visual_contact(request, "wrong-token")
    assert exc.value.status_code == 401


def test_contact_endpoint_records_phone_only_after_visual_search(monkeypatch):
    calls = []
    session = SessionState(session_id="chat_one")
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api, "has_visual_search", lambda _: True)
    monkeypatch.setattr(chat_api, "export_enabled", lambda: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(chat_api.session_service, "set_user_profile", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda _, role, content, **kwargs: session.messages.append(ChatMessage(role=role, content=content)))
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *args, **kwargs: calls.append((args, kwargs)))
    response = chat_api.submit_visual_contact(ChatContactRequest(session_id="chat_one", phone="0901234567"), "token")
    assert response.accepted is True
    assert response.reply_message == chat_api.CONTACT_CONFIRMATION_MESSAGE
    assert len(calls) == 3
    assert calls[0][1]["name"] is None
    assert calls[0][1]["phone"] == "0901234567"
    assert session.messages[-1].content == response.reply_message
    assert session.messages[-2].content == "[Khách đã cung cấp thông tin liên hệ]"


def test_typed_phone_uses_same_confirmation_and_persists_it(monkeypatch):
    session = SessionState(session_id="chat_one")
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "_capture_offered_contact", lambda *args: True)
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda _, role, content, **kwargs: session.messages.append(ChatMessage(role=role, content=content)))
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *args, **kwargs: None)

    response = chat_api.chat_with_askme(chat_api.ChatRequest(session_id="chat_one", message="0901234567"), "token")

    assert response.reply_message == chat_api.CONTACT_CONFIRMATION_MESSAGE
    assert response.has_contact_info is True
    assert session.messages[-1].content == response.reply_message


def test_contact_endpoint_does_not_confirm_when_recording_fails(monkeypatch):
    messages = []
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api, "has_visual_search", lambda _: True)
    monkeypatch.setattr(chat_api, "export_enabled", lambda: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: SessionState(session_id="chat_one"))
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda *args, **kwargs: messages.append(args))
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("db unavailable")))

    with pytest.raises(HTTPException) as exc:
        chat_api.submit_visual_contact(ChatContactRequest(session_id="chat_one", phone="0901234567"), "token")

    assert exc.value.status_code == 503
    assert messages == []


def test_phone_only_completes_contact_name_stays_optional():
    phone_only = capture_contact("0901234567")
    name_only = capture_contact("Tên: Nguyễn An")
    assert phone_only.complete is True
    assert phone_only.profile["name"] is None
    assert name_only.complete is False
    assert name_only.missing_fields == ("phone",)


def test_filename_uses_vietnam_time_and_phone():
    instant = datetime(2026, 11, 15, 7, 30, 25, tzinfo=timezone.utc)
    assert service._filename("0901234567", instant) == "0901234567_20261115_143025.txt"
