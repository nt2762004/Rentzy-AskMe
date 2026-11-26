"""The writer gets backend-selected facts and chooses its own wording."""

import json
from types import SimpleNamespace

from app.services import reply_writer
from app.services.agent_instructions import PRODUCT_SYSTEM_INSTRUCTION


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


def test_writer_failure_uses_backend_action_status(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(
        RuntimeError("provider unavailable")
    ))
    evidence = [{"kind": "action_result", "action_name": "request_consultation", "status": "requires_information"}]
    assert "biểu mẫu" in reply_writer.write_reply("tư vấn giúp tôi", evidence, agent="support")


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


def test_writer_does_not_replace_a_valid_reply_with_a_generic_error(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, size M ạ."}, ensure_ascii=False)
    ))
    evidence = [{"kind": "product_facts", "facts": [{"sizes_current": ["M"], "fields": ["size"]}]}]
    assert reply_writer.write_reply("còn size gì", evidence, agent="product") == "Dạ, size M ạ."
