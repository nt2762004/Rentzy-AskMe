"""Focused regression checks for the consultation export outbox."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.consultation_export import ConsultationExport, utc_now
from app.models.document import Base
from app.services import consultation_export as service
from app.services import reply_writer
from app.schemas.chat import ChatMessage, SessionState
from app.api.v1 import chat as chat_api
from app.schemas.chat import ChatContactRequest
from app.services.contact_capture import capture_contact
from app.core.actions import PendingAction
from app.services.customer_identity import customer_identity_service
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
        contact_invited=True,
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

    session.user_profile = {"phone": "0901234567"}
    session.has_contact_info = True
    session.consultation_requested = True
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


def test_temporary_chat_does_not_touch_export_db_until_contact(monkeypatch):
    session = SessionState(
        session_id="temporary-chat",
        messages=[ChatMessage(role="user", content="Mẫu này giá thuê bao nhiêu?")],
        visual_searches=[{"result_type": "exact_match", "products": [{"product_id": "10879"}], "recommendations": []}],
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(service, "SessionLocal", lambda: (_ for _ in ()).throw(AssertionError("No DB before contact")))
    service.enqueue_update(session.session_id)


def test_text_only_consultation_is_exported_after_confirmed_request(monkeypatch):
    factory = _db(monkeypatch)
    session = SessionState(
        session_id="text-only-consultation",
        messages=[ChatMessage(role="user", content="Nhờ nhân viên tư vấn giúp mình")],
        pending_action=PendingAction(name="request_consultation", source="heuristic", missing_fields=["phone"]),
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    service.enqueue_contact(session.session_id, phone="0901234567", name=None, email=None)
    with factory() as db:
        row = db.get(ConsultationExport, session.session_id)
        assert row.snapshot["visual_searches"] == []
        assert "Nhờ nhân viên tư vấn giúp mình" in service._render_txt(row)
        assert "CÁC LẦN TRA ẢNH" not in service._render_txt(row)


def test_contact_waits_in_outbox_while_drive_is_disconnected(monkeypatch):
    factory = _db(monkeypatch)
    session = SessionState(
        session_id="drive-offline",
        messages=[ChatMessage(role="user", content="Tôi muốn tư vấn mẫu này")],
        visual_searches=[{"result_type": "exact_match", "products": [{"product_id": "10879", "name": "LAVIE20"}], "recommendations": []}],
        contact_invited=True,
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    connected = False
    monkeypatch.setattr(service, "export_enabled", lambda: connected)
    synced = []
    monkeypatch.setattr(service, "_sync_drive", lambda row, content: synced.append(content) or "file-one")

    service.enqueue_contact(session.session_id, phone="0901234567", name=None, email=None)
    service.process_pending()
    assert synced == []
    with factory() as db:
        row = db.get(ConsultationExport, session.session_id)
        assert row.phone == "0901234567"
        assert row.snapshot["messages"][0]["content"] == "Tôi muốn tư vấn mẫu này"

    connected = True
    service.process_pending()
    assert len(synced) == 1
    with factory() as db:
        row = db.get(ConsultationExport, session.session_id)
        assert row.drive_file_id == "file-one"
        assert row.revision == row.synced_revision


def test_typed_contact_is_not_confirmed_if_outbox_write_fails(monkeypatch):
    session = SessionState(
        session_id="contact-write-failed",
        pending_action=PendingAction(
            name="request_consultation", source="llm", missing_fields=["phone"],
        ),
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(service.session_service, "save_session", lambda _: True)

    def fail_before_confirmation(_profile):
        raise RuntimeError("database unavailable")

    with pytest.raises(RuntimeError, match="database unavailable"):
        customer_identity_service.process_message(
            session.session_id, "0901234567",
            before_contact_confirmed=fail_before_confirmation,
        )
    assert session.has_contact_info is False
    assert session.user_profile is None
    assert session.messages == []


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
    from app.services import drive_oauth

    calls = []
    session = SessionState(session_id="chat_one", visual_searches=[{"products": []}], contact_invited=True)
    monkeypatch.setattr(chat_api, "_try_write_reply", lambda *_, **__: ("Dạ, Rentzy đã ghi nhận thông tin liên hệ của Nàng ạ.", None))
    monkeypatch.setattr(drive_oauth, "ready", lambda: False)
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(chat_api.session_service, "set_user_profile", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda _, role, content, **kwargs: session.messages.append(ChatMessage(role=role, content=content)))
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *args, **kwargs: calls.append((args, kwargs)))
    response = chat_api.submit_visual_contact(ChatContactRequest(session_id="chat_one", phone="0901234567"), "token")
    assert response.accepted is True
    assert response.reply_message == "Dạ, Rentzy đã ghi nhận thông tin liên hệ của Nàng ạ."
    assert len(calls) == 3
    assert calls[0][1]["name"] is None
    assert calls[0][1]["phone"] == "0901234567"
    assert session.messages[-1].content == response.reply_message
    assert session.messages[-2].content == "[Khách đã cung cấp thông tin liên hệ]"


def test_typed_phone_uses_same_confirmation_and_persists_it(monkeypatch):
    session = SessionState(session_id="chat_one")
    monkeypatch.setattr(chat_api, "_try_write_reply", lambda *_, **__: ("Dạ, Rentzy đã ghi nhận thông tin liên hệ của Nàng ạ.", None))
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "_capture_offered_contact", lambda *args: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda _, role, content, **kwargs: session.messages.append(ChatMessage(role=role, content=content)))
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *args, **kwargs: None)

    response = chat_api.chat_with_askme(chat_api.ChatRequest(session_id="chat_one", message="0901234567"), "token")

    assert response.reply_message == "Dạ, Rentzy đã ghi nhận thông tin liên hệ của Nàng ạ."
    assert response.has_contact_info is True
    assert session.messages[-1].content == response.reply_message


def test_contact_is_accepted_even_when_reply_writer_fails(monkeypatch):
    session = SessionState(session_id="chat_reply_failure", visual_searches=[{"products": []}], contact_invited=True)
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(chat_api.session_service, "set_user_profile", lambda *_, **__: None)
    monkeypatch.setattr(chat_api.session_service, "mark_consultation_requested", lambda *_: None)
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda _, role, content, **__: session.messages.append(ChatMessage(role=role, content=content)))
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(chat_api, "_try_write_reply", lambda *_, **__: ("", "reply_generation_failed"))

    response = chat_api.submit_visual_contact(
        ChatContactRequest(session_id="chat_reply_failure", phone="0901234567"), "token",
    )
    assert response.accepted is True
    assert response.reply_message == reply_writer.SAFE_REPLY_FALLBACK
    assert response.reply_error == "reply_generation_failed"
    assert session.messages[-1].role == "assistant"
    assert session.messages[-1].content == reply_writer.SAFE_REPLY_FALLBACK


def test_contact_endpoint_does_not_confirm_when_recording_fails(monkeypatch, caplog):
    messages = []
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: SessionState(
        session_id="chat_one", visual_searches=[{"products": []}], contact_invited=True,
    ))
    monkeypatch.setattr(chat_api.session_service, "add_message", lambda *args, **kwargs: messages.append(args))
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("db unavailable")))

    with pytest.raises(HTTPException) as exc:
        chat_api.submit_visual_contact(ChatContactRequest(session_id="chat_one", phone="0901234567"), "token")

    assert exc.value.status_code == 503
    assert messages == []
    assert "ContactEnqueueFailed" in caplog.text
    assert "0901234567" not in caplog.text


def test_contact_endpoint_distinguishes_session_failure_after_outbox_commit(monkeypatch, caplog):
    stored = []
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_: True)
    monkeypatch.setattr(chat_api.session_service, "get_session", lambda _: SessionState(
        session_id="chat_one", consultation_requested=True,
    ))
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *args, **kwargs: stored.append((args, kwargs)))
    monkeypatch.setattr(chat_api.session_service, "set_user_profile", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("redis unavailable")))

    with pytest.raises(HTTPException) as exc:
        chat_api.submit_visual_contact(ChatContactRequest(session_id="chat_one", phone="0901234567"), "token")

    assert len(stored) == 1
    assert exc.value.status_code == 503
    assert "đã được tiếp nhận" in exc.value.detail
    assert "ContactSessionFailed" in caplog.text
    assert "0901234567" not in caplog.text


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


def test_txt_binds_each_question_to_its_resolved_product(monkeypatch):
    session = SessionState(
        session_id="chat-multiple-products",
        product_contexts=[
            {"products": [{"product_id": "10879", "name": "LAVIE20"}]},
            {"products": [{"product_id": "5313", "name": "AZURE1"}]},
        ],
        visual_searches=[
            {"result_type": "exact_match", "products": [{"product_id": "10879", "name": "LAVIE20"}]},
            {"result_type": "exact_match", "products": [{"product_id": "5313", "name": "AZURE1"}]},
        ],
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(service.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", None)

    session.messages.append(ChatMessage(role="user", content="Tư vấn mẫu này đi"))
    service.session_service.record_asked_products(
        session.session_id, [{"product_id": "10879", "name": "Tên từ LLM không đáng tin"}],
        action_name="offer_visual_contact",
    )
    session.messages.append(ChatMessage(role="assistant", content="Mình sẽ hỗ trợ."))
    session.messages.append(ChatMessage(role="user", content="Tư vấn mẫu này luôn nhé"))
    service.session_service.record_asked_products(
        session.session_id, [{"product_id": "5313", "name": "Tên sai"}],
        action_name="offer_visual_contact",
    )
    snapshot = service._snapshot(session.session_id)
    row = ConsultationExport(session_id=session.session_id, phone="0901234567", snapshot=snapshot)
    txt = service._render_txt(row)

    assert "- [ƯU TIÊN TƯ VẤN] LAVIE20 (mã 10879)" in txt
    assert "- [ƯU TIÊN TƯ VẤN] AZURE1 (mã 5313)" in txt
    assert "- Mã 10879 — LAVIE20:\n  - Khách muốn nhân viên tư vấn mẫu này" in txt
    assert "- Mã 5313 — AZURE1:\n  - Khách muốn nhân viên tư vấn mẫu này" in txt
    assert "Tên từ LLM không đáng tin" not in txt.split("CÂU HỎI ĐÃ NÊU")[1]
    assert "- Tư vấn mẫu này đi" not in txt
    assert "- Tư vấn mẫu này luôn nhé" not in txt


def test_unresolved_question_is_not_assigned_a_product(monkeypatch):
    session = SessionState(
        session_id="chat-ambiguous",
        messages=[ChatMessage(role="user", content="Mẫu thứ 3 giá bao nhiêu?")],
        product_contexts=[{"products": [{"product_id": "10", "name": "Mẫu 10"}]}],
    )
    monkeypatch.setattr(service.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(service.session_service, "save_session", lambda _: True)
    service.session_service.record_asked_products(session.session_id, [])
    service.session_service.record_asked_products(
        session.session_id, [{"product_id": "999", "name": "Mẫu chưa hiển thị"}],
    )
    assert session.product_request_events == []


def test_llm_product_question_is_bound_only_by_backend_turn(monkeypatch):
    from types import SimpleNamespace

    snapshot = {
        "messages": [{"role": "user", "content": "Tôi là Nguyễn An, số 0901234567, tư vấn mẫu này"}],
        "product_request_events": [{
            "user_turn": 1,
            "products": [{"product_id": "5313", "name": "AZURE1"}],
            "action_name": "offer_visual_contact",
        }],
    }
    prompts = []
    configs = []

    def generate_content(**kwargs):
        prompts.append(kwargs["contents"])
        configs.append(kwargs["config"])
        return SimpleNamespace(text='{"product_questions":[{"user_turn":1,"summary":"Muốn tư vấn trực tiếp mẫu này"},{"user_turn":2,"summary":"Sai lượt"}]}')

    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(service.llm_service, "generate_content", generate_content)
    notes = service._llm_notes(snapshot, "Nguyễn An")
    lines, bound = service._product_question_lines(snapshot, notes)
    assert bound == {1}
    assert lines == ["- Mã 5313 — AZURE1: Muốn tư vấn trực tiếp mẫu này"]
    assert "0901234567" not in prompts[0]
    assert "Nguyễn An" not in prompts[0]
    assert "5313" not in prompts[0]
    assert "trích xuất nhu cầu tư vấn" in configs[0].system_instruction


def test_consultation_summary_retries_with_fallback_model(monkeypatch):
    from types import SimpleNamespace

    calls = []

    class ServerError(Exception):
        code = 500

    def generate_content(**kwargs):
        calls.append(kwargs["model"])
        if len(calls) == 1:
            raise ServerError("temporary failure")
        return SimpleNamespace(text='{"needs":["Tư vấn đặt thuê"]}')

    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(service.settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite")
    monkeypatch.setattr(service.settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash-lite"])
    monkeypatch.setattr(service.llm_service, "_client", SimpleNamespace(
        models=SimpleNamespace(generate_content=generate_content)
    ))

    notes = service._llm_notes({"messages": [{"role": "user", "content": "Tư vấn đặt thuê"}]}, None)
    assert notes["needs"] == ["Tư vấn đặt thuê"]
    assert calls == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]


def test_multiple_product_questions_in_one_turn_keep_their_own_meaning():
    from app.services.consultation_export import _product_question_lines

    snapshot = {"product_request_events": [
        {"user_turn": 1, "task_index": 0, "sub_intent": "product_price",
         "products": [{"product_id": "A", "name": "Mẫu A"}]},
        {"user_turn": 1, "task_index": 1, "sub_intent": "product_size",
         "products": [{"product_id": "B", "name": "Mẫu B"}]},
    ]}
    lines, bound = _product_question_lines(snapshot, {
        "product_questions": {1: "Khách hỏi giá mẫu A"},
    })
    assert bound == {1}
    assert "Mã A — Mẫu A: Khách hỏi giá thuê mẫu này" in lines[0]
    assert "Mã B — Mẫu B: Khách hỏi size của mẫu này" in lines[1]


def test_legacy_snapshot_keeps_unlinked_question_without_guessing_product(monkeypatch):
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", None)
    row = ConsultationExport(
        session_id="legacy", phone="0901234567",
        snapshot={
            "messages": [{"role": "user", "content": "Tư vấn mẫu này"}],
            "asked_products": [{"product_id": "5313", "name": "AZURE1"}],
            "visual_searches": [{"result_type": "exact_match", "products": [{"product_id": "5313", "name": "AZURE1"}]}],
        },
    )
    txt = service._render_txt(row)
    assert "- Tư vấn mẫu này" in txt
    assert "Mã 5313 — AZURE1:" not in txt


def test_summary_keeps_format_but_compacts_products_and_repeated_notes(monkeypatch):
    snapshot = {
        "messages": [
            {"role": "user", "content": "Mẫu La Vie giá thuê bao nhiêu?"},
            {"role": "user", "content": "Mẫu La Vie có size nào?"},
            {"role": "user", "content": "Tư vấn chi tiết mẫu La Vie giúp tôi"},
            {"role": "user", "content": "Mẫu JOSEP10 có size gì?"},
        ],
        "visual_searches": [{
            "result_type": "no_confident_match",
            "products": [],
            "recommendations": [
                {"product_id": "6426", "name": "JOSEP10 - Đầm lưới kiểu xẻ tà"},
                {"product_id": "10879", "name": "LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem"},
            ],
        }],
        "asked_products": [
            {"product_id": "6426", "name": "JOSEP10 - Đầm lưới kiểu xẻ tà"},
            {"product_id": "10879", "name": "LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem"},
        ],
        "product_request_events": [
            {"user_turn": 1, "task_index": 0, "sub_intent": "product_price",
             "products": [{"product_id": "10879", "name": "LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem"}]},
            {"user_turn": 2, "task_index": 0, "sub_intent": "product_size",
             "products": [{"product_id": "10879", "name": "LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem"}]},
            {"user_turn": 3, "task_index": 0, "action_name": "request_consultation",
             "products": [{"product_id": "10879", "name": "LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem"}]},
            {"user_turn": 4, "task_index": 0, "sub_intent": "product_size",
             "products": [{"product_id": "6426", "name": "JOSEP10 - Đầm lưới kiểu xẻ tà"}]},
        ],
    }
    monkeypatch.setattr(service, "_llm_notes", lambda *_: {
        "needs": ["Tư vấn thông tin thuê mẫu La Vie"],
        "questions": ["Giá thuê của sản phẩm là bao nhiêu?", "Sản phẩm có những size nào?"],
        "handoff": ["Khách hàng đã gửi ảnh", "Khách hàng đã cung cấp thông tin liên hệ"],
    })
    row = ConsultationExport(
        session_id="multi-product-summary",
        phone="0901234567",
        name="Tuấn",
        snapshot=snapshot,
    )

    txt = service._render_txt(row)

    for heading in (
        "CÁC LẦN TRA ẢNH VÀ MẪU ĐÃ HIỂN THỊ",
        "MẪU KHÁCH ĐÃ HỎI RÕ TRONG CHAT",
        "NHU CẦU",
        "CÂU HỎI ĐÃ NÊU",
        "NHÂN VIÊN CẦN TIẾP TỤC",
    ):
        assert heading in txt
    assert txt.count("Các mẫu gợi ý tham khảo, chưa xác nhận khớp:") == 1
    assert "- [ƯU TIÊN TƯ VẤN] LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem (mã 10879)" in txt
    assert "- JOSEP10 - Đầm lưới kiểu xẻ tà (mã 6426)" in txt
    assert txt.count("- Mã 10879 — LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem:") == 1
    assert "  - Khách hỏi giá thuê mẫu này" in txt
    assert "  - Khách hỏi size của mẫu này" in txt
    assert "  - Khách muốn nhân viên tư vấn mẫu này" in txt
    assert "- Giá thuê của sản phẩm là bao nhiêu?" not in txt
    assert "- Sản phẩm có những size nào?" not in txt
    assert "Khách hàng đã gửi ảnh" not in txt
    assert "Khách hàng đã cung cấp thông tin liên hệ" not in txt
    assert "- Ưu tiên tư vấn LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem theo các nội dung khách đã hỏi." in txt
