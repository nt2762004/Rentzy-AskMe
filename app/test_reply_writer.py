"""The writer gets backend-selected facts and chooses its own wording."""

import json
from types import SimpleNamespace
import pytest

from app.services import reply_writer
from app.services.agent_instructions import (
    BOOKING_SYSTEM_INSTRUCTION,
    GENERAL_SYSTEM_INSTRUCTION,
    OVERVIEW_SYSTEM_INSTRUCTION,
    PRODUCT_SYSTEM_INSTRUCTION,
    SUPPORT_SYSTEM_INSTRUCTION,
)
from app.core.greetings import (
    FAST_REPLY_CONTINUATION_GREETING_MESSAGE,
    FAST_REPLY_GREETING_MESSAGE,
)
from app.core.pii import get_safe_user_context
from app.core.actions import ActionRequest
from app.services.action_workflow import action_workflow_service
from app.services.reply_evidence import action_result_evidence


def test_product_size_reply_is_returned_without_wording_checks(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ mẫu này còn size M ạ."}, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    evidence = [{"kind": "product_facts", "facts": [{
        "product_id": "1234", "name": "Chân váy golf", "fields": ["size"],
        "sizes_current": ["M"], "sizes_displayed": ["M"],
    }]}]
    assert reply_writer.write_reply("mẫu có size gì vậy", evidence, agent="product") == "Dạ mẫu này còn size M ạ."
    assert len(calls) == 1
    assert json.loads(calls[0]["contents"])["evidence"] == evidence
    assert PRODUCT_SYSTEM_INSTRUCTION in calls[0]["config"].system_instruction


def test_writer_masks_customer_identity_before_sending_facts(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ, mẫu có size M ạ."}, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    evidence = [{"kind": "product_facts", "facts": [{"name": "Mẫu A", "sizes_current": ["M"],
                 "phone": "0901234567"}]}]
    reply_writer.write_reply("Tôi là Nguyễn Văn A, số 0901234567; mẫu có size gì?", evidence,
                             agent="product", profile={"name": "Nguyễn Văn A", "phone": "0901234567"})
    assert "0901234567" not in calls[0]["contents"]
    assert "Nguyễn Văn A" not in calls[0]["contents"]


def test_writer_failure_reports_error_without_fabricating_action_reply(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(
        RuntimeError("provider unavailable")
    ))
    evidence = [{"kind": "action_result", "action_name": "request_consultation", "status": "requires_information"}]
    with pytest.raises(reply_writer.ReplyWriterError) as error:
        reply_writer.write_reply("tư vấn giúp tôi", evidence, agent="support")
    assert error.value.code == "reply_generation_failed"


def test_consultation_consent_is_written_from_pending_action(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ, bạn điền số điện thoại trong form để Rentzy liên hệ nhé."}, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    evidence = [{"kind": "action_result", "action_name": "request_consultation", "status": "requires_information"}]
    assert "điền số điện thoại" in reply_writer.write_reply("ok tư vấn đi", evidence, agent="product")
    assert json.loads(calls[0]["contents"])["evidence"] == evidence
    assert "biểu mẫu đang mở" in calls[0]["config"].system_instruction


def test_contact_confirmation_receives_backend_working_hour_sla(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({
            "reply_message": "Dạ, Rentzy sẽ liên hệ trong vòng 8 giờ làm việc ạ.",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    evidence = [{
        "kind": "identity_result",
        "status": "contact_recorded",
        "consultation_follow_up": {
            "expected_contact_within_working_hours": 8,
            "expected_contact_deadline_display": "14:00 ngày 27/11/2026",
        },
    }]

    reply_writer.write_reply("Tôi đã gửi số điện thoại", evidence, agent="support")

    payload = json.loads(calls[0]["contents"])
    assert payload["evidence"] == evidence
    assert "Không tự đổi, tính lại hoặc hứa một thời hạn khác" in calls[0]["config"].system_instruction


def test_classifier_outage_clarification_does_not_claim_service_is_down(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({
            "reply_message": "Dạ, mình chưa hiểu rõ ý bạn lắm. Bạn nói lại giúp mình nhé.",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    evidence = [{"kind": "clarification", "reason": "classifier_unavailable", "options": []}]

    result = reply_writer.write_reply("ý tôi là cái kia", evidence, agent="general")

    assert "nói lại" in result
    instruction = calls[0]["config"].system_instruction
    assert "không nói toàn bộ dịch vụ hoặc hệ thống đang không khả dụng" in instruction


def test_writer_does_not_replace_a_valid_reply_with_a_generic_error(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, size M ạ."}, ensure_ascii=False)
    ))
    evidence = [{"kind": "product_facts", "facts": [{"sizes_current": ["M"], "fields": ["size"]}]}]
    assert reply_writer.write_reply("còn size gì", evidence, agent="product") == "Dạ, size M ạ."


def test_writer_accepts_natural_plain_text_and_rejects_unapproved_link(monkeypatch):
    evidence = [{"kind": "product_facts", "facts": [{"name": "Mẫu A", "sizes_current": ["M"]}]}]
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(text="Mẫu A có size M ạ."))
    assert reply_writer.write_reply("mẫu có size gì", evidence, agent="product") == "Mẫu A có size M ạ."

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(text="Xem https://evil.example/collect"))
    with pytest.raises(reply_writer.ReplyWriterError):
        reply_writer.write_reply("mẫu có size gì", evidence, agent="product")


def test_writer_accepts_exact_https_url_from_backend_ui_action(monkeypatch):
    url = "https://support.example/contact/rentzy"
    evidence = [{
        "kind": "action_result",
        "action_name": "contact_support",
        "status": "success",
        "available_actions": [{"type": "open_support", "url": url}],
    }]
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": f"Mở {url}"})
    ))

    assert reply_writer.write_reply("liên hệ hỗ trợ", evidence, agent="support") == f"Mở {url}"


def test_writer_does_not_trust_external_url_outside_backend_ui_action(monkeypatch):
    url = "https://support.example/contact/rentzy"
    evidence = [{"kind": "action_result", "status": "success", "data": {"url": url}}]
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": f"Mở {url}"})
    ))

    with pytest.raises(reply_writer.ReplyWriterError) as error:
        reply_writer.write_reply("liên hệ hỗ trợ", evidence, agent="support")
    assert error.value.detail == "unapproved_url"


def test_writer_uses_successful_authoritative_template_without_calling_llm(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: pytest.fail("LLM must not be called"))
    evidence = [{
        "kind": "action_result",
        "action_name": "contact_support",
        "status": "success",
        "response_mode": "template",
        "template_reply": "Bạn có thể liên hệ hỗ trợ bằng nút bên dưới.",
        "available_actions": [{"type": "open_support", "url": "https://support.example/contact"}],
    }]

    assert reply_writer.write_reply("liên hệ hỗ trợ", evidence, agent="support") == evidence[0]["template_reply"]


def test_product_image_replay_uses_grounded_template_without_calling_llm(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: pytest.fail("LLM must not be called"))
    evidence = [{
        "kind": "product_image",
        "status": "shown",
        "product": {
            "product_id": "5313",
            "name": "LAVIE20* – Đầm ngắn tà dài La Tierra Missa kem",
            "primary_image_url": "https://cdn.example/products/5313.jpg",
        },
    }]

    reply = reply_writer.write_reply("Cho tôi xem lại ảnh mẫu này", evidence, agent="product")

    assert reply == "Đây là ảnh của mẫu LAVIE20* – Đầm ngắn tà dài La Tierra Missa kem mà bạn vừa xem."
    assert "https://" not in reply


def test_product_image_replay_does_not_echo_unsafe_product_name(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: pytest.fail("LLM must not be called"))
    evidence = [{
        "kind": "product_image",
        "status": "shown",
        "product": {"product_id": "5313", "name": "Xem https://evil.example/collect"},
    }]

    assert reply_writer.write_reply("Cho tôi xem lại ảnh", evidence, agent="product") == "Đây là ảnh mẫu bạn vừa xem."


def test_zalo_tool_produces_authoritative_template_evidence(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: pytest.fail("LLM must not be called"))
    result = action_workflow_service.execute(
        "reply_writer_zalo_template",
        ActionRequest(name="get_zalo_support", source="llm", confidence=1.0),
    )
    evidence = action_result_evidence("get_zalo_support", result)

    assert result.status == "success"
    assert evidence["response_mode"] == "template"
    assert evidence["template_reply"] == "Bạn có thể liên hệ Rentzy qua Zalo bằng nút bên dưới."
    assert reply_writer.write_reply("cho tôi xin Zalo", [evidence], agent="support") == evidence["template_reply"]


@pytest.mark.parametrize(
    ("agent", "expected_instruction"),
    [
        ("product", PRODUCT_SYSTEM_INSTRUCTION),
        ("overview", OVERVIEW_SYSTEM_INSTRUCTION),
        ("support", SUPPORT_SYSTEM_INSTRUCTION),
        ("general", GENERAL_SYSTEM_INSTRUCTION),
        ("booking", BOOKING_SYSTEM_INSTRUCTION),
    ],
)
def test_all_system_instructions_enforce_rentzy_ban_pronouns(monkeypatch, agent, expected_instruction):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ Rentzy hỗ trợ bạn ngay ạ."}, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    assert "luôn tự xưng là 'Rentzy'" in expected_instruction
    assert "không xưng 'tôi' hoặc 'mình'" in expected_instruction
    assert "luôn gọi người dùng là 'bạn'" in expected_instruction

    reply_writer.write_reply("tư vấn giúp mình", [{"kind": "overview", "text": "Rentzy cho thuê đầm dự tiệc"}], agent=agent)
    assert len(calls) == 1
    assert expected_instruction in calls[0]["config"].system_instruction


def test_greetings_and_safe_user_context_use_rentzy_and_ban():
    for greeting in (FAST_REPLY_GREETING_MESSAGE, FAST_REPLY_CONTINUATION_GREETING_MESSAGE):
        assert "Rentzy" in greeting
        assert "bạn" in greeting.lower()
        assert "Nàng" not in greeting
        assert "mình" not in greeting.lower()
        assert "tôi" not in greeting.lower()

    assert get_safe_user_context(None)["name"] == "bạn"
    assert get_safe_user_context({})["name"] == "bạn"


def test_write_segmented_reply_splits_and_maps_attachments(monkeypatch):
    def fake_generate(**kwargs):
        return SimpleNamespace(text=json.dumps({
            "reply_segments": [
                {"text": "Mẫu đầm đỏ dáng xòe có giá thuê 350.000đ và đủ size S, M cho bạn ạ.", "topic": "product"},
                {"text": "Về gói hội viên, Rentzy có gói 3.900.000đ và 4.900.000đ với thời hạn 2 năm.", "topic": "overview"},
                {"text": "Bạn muốn Rentzy mở biểu mẫu để tư vấn chi tiết hơn không ạ?", "topic": "support"},
            ],
            "reply_message": "Tổng hợp",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", fake_generate)
    full, segments, attachments = reply_writer.write_segmented_reply(
        "Mẫu này giá sao và gói hội viên thế nào?",
        [
            {"kind": "product_facts", "facts": [{"name": "Đầm đỏ", "price_current": 350000}]},
            {"kind": "overview", "text": "Gói hội viên 2 năm"},
        ],
        agent="general",
        has_products=True,
        has_sources=True,
        has_actions=True,
        has_options=True,
        require_contact=True,
    )

    assert len(segments) == 3
    assert "350.000đ" in full and "hội viên" in full
    assert attachments[0] == ["products"]
    assert attachments[1] == ["knowledge_assets"]
    assert set(attachments[2]) == {"suggested_options", "actions", "contact_form"}


def test_write_segmented_reply_caps_to_four_and_enforces_segment_safety(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({
            "reply_segments": [
                {"text": "Đoạn 1", "topic": "general"},
                {"text": "Đoạn 2", "topic": "general"},
                {"text": "Đoạn 3", "topic": "general"},
                {"text": "Đoạn 4", "topic": "general"},
                {"text": "Đoạn 5 không được rơi mất", "topic": "general"},
            ],
        }, ensure_ascii=False)
    ))
    _, segments, _ = reply_writer.write_segmented_reply(
        "Nhiều ý", [{"kind": "overview", "text": "info"}], agent="overview",
    )
    assert len(segments) == 4
    assert "Đoạn 5 không được rơi mất" in segments[3]

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({
            "reply_segments": [
                {"text": "Đoạn hợp lệ", "topic": "general"},
                {"text": "Mở https://evil.example/phish", "topic": "support"},
            ],
        }, ensure_ascii=False)
    ))
    with pytest.raises(reply_writer.ReplyWriterError):
        reply_writer.write_segmented_reply("Test safety", [{"kind": "overview", "text": "info"}])


def test_fallback_split_segments_keeps_markdown_tables_intact():
    table_reply = (
        "Rentzy gửi bạn bảng giá tham khảo.\n\n"
        "| Gói | Giá |\n\n"
        "| --- | --- |\n\n"
        "| Cơ bản | 3.900.000đ |\n\n"
        + "Nếu bạn cần tư vấn riêng hãy cho Rentzy biết thêm nhu cầu nhé. " * 3
    )
    parts = reply_writer._fallback_split_segments(table_reply)
    joined_tables = [part for part in parts if "|" in part]
    assert len(joined_tables) == 1
    assert "| Cơ bản | 3.900.000đ |" in joined_tables[0]
