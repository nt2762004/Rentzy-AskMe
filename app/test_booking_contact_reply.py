"""Booking advice and public contact details reach the answer writer."""

import json
from types import SimpleNamespace

from app.agents.booking.nodes import generate_booking_response_node
from app.agents.support.contact import SUPPORT_PHONE, SUPPORT_PHONE_DISPLAY
from app.services import reply_writer


def test_booking_writer_receives_public_hotline_and_consultation_purpose(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Please contact our rental adviser."}))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    booking = generate_booking_response_node({"booking_type": "rental_booking", "collect_evidence": True})
    evidence = [booking["reply_evidence"], {"kind": "consultation_offer", "status": "available"}]
    reply_writer.write_reply("How can I rent?", evidence, agent="booking")
    payload = json.loads(calls[0]["contents"])
    assert payload["evidence"][0]["hotline"] == SUPPORT_PHONE
    assert payload["evidence"][0]["consultation_available"] is True
    assert "đặt thuê" in payload["evidence"][0]["consultation_purpose"]
    assert "đặt thuê" in calls[0]["config"].system_instruction


def test_public_hotline_survives_redaction_but_customer_phone_does_not(monkeypatch):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Our hotline is available."}))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    evidence = [{
        "kind": "support", "hotline": SUPPORT_PHONE,
        "action_result": {"phone": SUPPORT_PHONE, "display_phone": SUPPORT_PHONE_DISPLAY},
        "customer": {"phone": "0901234567", "note": "Call 0901234567"},
    }]
    reply_writer.write_reply("Call me at 0901234567", evidence, agent="support",
                             profile={"phone": "0901234567"})
    payload = calls[0]["contents"]
    assert SUPPORT_PHONE in payload
    assert SUPPORT_PHONE_DISPLAY in payload
    assert "0901234567" not in payload
