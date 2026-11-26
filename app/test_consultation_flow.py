"""Consultation invitation, consent and contact capture regressions."""

import json
from types import SimpleNamespace

import pytest

from app.api.v1 import chat as chat_api
from app.core.actions import ActionRequest, PendingAction
from app.graph import dialogue_graph as graph
from app.services import action_workflow, consultation_export, customer_identity, reply_writer, session as session_module, turn_orchestrator
from app.services.consultation_flow import consultation_decision, unavailable_reasons
from app.services.session import SessionService
from app.services.classifier import IntentClassificationResult
from app.schemas.chat import ChatContactRequest, ChatRequest


@pytest.fixture
def sessions(monkeypatch):
    store = SessionService.__new__(SessionService)
    store._redis_client = None
    store._memory_store = {}
    for module in (chat_api, graph, action_workflow, consultation_export, customer_identity, session_module):
        monkeypatch.setattr(module, "session_service", store)
    return store


def test_missing_facts_offer_consultation_and_consent_opens_form_despite_writer_error(monkeypatch, sessions):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(RuntimeError("ServerError")))
    product = {"product_id": "17", "name": "DAISY17 - Đầm Solei đen"}
    sessions.save_session(sessions.get_session("chat-offer"))
    first = turn_orchestrator.run_turn_tasks(
        "chat-offer", "Mẫu này thuê trong bao nhiêu ngày?",
        lambda _: {
            "intent": "product", "handled_by": "product_agent",
            "reply_evidence": {"kind": "product_facts", "status": "found", "facts": [{
                **product, "fields": ["rental_duration"],
                "duration_status": "not_provided_by_catalog_or_card",
            }]},
        },
        record_asked=lambda *_, **__: None,
    )
    assert "tư vấn" in first["reply_message"]
    assert first["suggested_options"] == ["Đồng ý tư vấn", "Chưa cần"]
    assert first["offer_contact"] is False
    assert sessions.get_session("chat-offer").pending_consultation_offer

    second = turn_orchestrator.run_turn_tasks(
        "chat-offer", "đồng ý tư vấn",
        lambda _: pytest.fail("Consent must not be reclassified as product facts"),
    )
    assert second["require_contact_info"] is True
    assert "biểu mẫu" in second["reply_message"]
    assert sessions.get_session("chat-offer").pending_action.name == "request_consultation"
    assert sessions.get_session("chat-offer").pending_consultation_offer is None


def test_partial_verified_answer_includes_consultation_offer_in_writer_evidence(monkeypatch, sessions):
    seen = {}

    def write(**kwargs):
        seen.update(json.loads(kwargs["contents"]))
        return SimpleNamespace(text=json.dumps({
            "reply_message": "Mẫu này thuê 150.000đ ạ. Mình chưa xác minh được chính sách cọc; Nàng muốn nhân viên tư vấn tiếp không?",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", write)
    monkeypatch.setattr(turn_orchestrator, "plan_turn_tasks", lambda *_, **__: (
        [turn_orchestrator.TurnTask("giá mẫu này"), turn_orchestrator.TurnTask("chính sách cọc")], False,
    ))

    def invoke(state):
        if "giá" in state["message"]:
            return {"intent": "product", "handled_by": "product_agent", "reply_evidence": {
                "kind": "product_facts", "status": "found", "facts": [{
                    "name": "Mẫu này", "fields": ["price"], "price_current": 150000,
                }],
            }}
        return {"intent": "overview", "handled_by": "overview_agent", "reply_evidence": {
            "kind": "overview", "status": "no_evidence", "knowledge_chunks": [],
        }}

    result = turn_orchestrator.run_turn_tasks(
        "chat-partial", "giá mẫu này và chính sách cọc", invoke,
        record_asked=lambda *_, **__: None,
    )
    assert "150.000đ" in result["reply_message"]
    assert "tư vấn" in result["reply_message"]
    assert [item["kind"] for item in seen["evidence"]] == ["product_facts", "overview", "consultation_offer"]
    assert sessions.get_session("chat-partial").pending_consultation_offer


def test_direct_consultation_after_size_question_reaches_form_when_writer_fails(monkeypatch, sessions):
    session = sessions.get_session("chat-direct")
    session.product_contexts = [{"source": "text_product_search", "products": [{
        "product_id": "17", "name": "DAISY17 - Đầm Solei đen", "available_sizes": ["S+"],
    }]}]
    sessions.save_session(session)
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_, **__: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", sub_intent="product_size", confidence=0.95,
        action_name="offer_visual_contact",
    ))
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(RuntimeError("ServerError")))
    response = chat_api.chat_with_askme(ChatRequest(session_id="chat-direct", message="ok tư vấn đi"), "token")
    assert response.require_contact_info is True
    assert response.handled_by == "action_workflow"
    assert sessions.get_session("chat-direct").pending_action.name == "request_consultation"


def test_decline_and_unrelated_agreement_do_not_open_form(monkeypatch, sessions):
    assert consultation_decision("đồng ý tư vấn") == "accepted"
    assert consultation_decision("dạ đồng ý ạ") == "accepted"
    assert consultation_decision("ok tư vấn đi") == "accepted"
    assert consultation_decision("chưa cần") == "declined"
    assert consultation_decision("đồng ý, giá mẫu đó sao?") is None
    sessions.set_consultation_offer("chat-decline", {"reasons": ["knowledge_unavailable"]})
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(RuntimeError("ServerError")))
    result = turn_orchestrator.run_turn_tasks(
        "chat-decline", "chưa cần", lambda _: pytest.fail("Decline must not invoke an agent"),
    )
    assert result["require_contact_info"] is False
    assert sessions.get_session("chat-decline").pending_consultation_offer is None


def test_text_only_contact_form_requires_prior_consultation_and_records_handoff(monkeypatch, sessions):
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_, **__: True)
    captured = []
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *args, **kwargs: captured.append((args, kwargs)))
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_, **__: None)
    session = sessions.get_session("chat-text-only")
    session.pending_action = PendingAction(name="request_consultation", source="heuristic", missing_fields=["phone"])
    sessions.save_session(session)
    response = chat_api.submit_visual_contact(
        ChatContactRequest(session_id="chat-text-only", phone="0901234567"), "token",
    )
    assert response.accepted is True
    assert captured[0][1]["phone"] == "0901234567"
    recorded = sessions.get_session("chat-text-only")
    assert recorded.consultation_requested is True
    assert recorded.pending_action is None
    assert recorded.has_contact_info is True

    with pytest.raises(Exception) as exc:
        chat_api.submit_visual_contact(
            ChatContactRequest(session_id="chat-uninvited", phone="0901234567"), "token",
        )
    assert exc.value.status_code == 409


def test_typed_phone_for_pending_consultation_queues_once(monkeypatch, sessions):
    session = sessions.get_session("chat-typed-phone")
    session.pending_action = PendingAction(name="request_consultation", source="heuristic", missing_fields=["phone"])
    sessions.save_session(session)
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_, **__: True)
    queued = []
    enqueue = lambda *args, **kwargs: queued.append((args, kwargs))
    monkeypatch.setattr(chat_api, "enqueue_contact", enqueue)
    monkeypatch.setattr(consultation_export, "enqueue_contact", enqueue)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_, **__: None)
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(RuntimeError("ServerError")))
    response = chat_api.chat_with_askme(
        ChatRequest(session_id="chat-typed-phone", message="0901234567"), "token",
    )
    assert response.identity_updated is True
    assert len(queued) == 1
    assert sessions.get_session("chat-typed-phone").consultation_requested is True


def test_verified_contact_handoff_is_persisted_before_action_success(monkeypatch, sessions):
    session = sessions.get_session("chat-verified")
    session.has_contact_info = True
    session.user_profile = {"phone": "0901234567"}
    sessions.save_session(session)
    queued = []
    monkeypatch.setattr(consultation_export, "enqueue_contact", lambda *args, **kwargs: queued.append((args, kwargs)))
    result = action_workflow.action_workflow_service.execute(
        "chat-verified", ActionRequest(name="request_consultation", source="heuristic", confidence=1.0),
    )
    assert result.status == "success"
    assert queued[0][1]["authorized"] is True
    assert sessions.get_session("chat-verified").consultation_requested is True


def test_missing_data_detection_ignores_ambiguous_reference():
    assert unavailable_reasons([{"kind": "product_facts", "status": "unresolved_product", "facts": []}]) == []
    assert unavailable_reasons([{"kind": "product_reference_ambiguous", "candidates": [1, 2]}]) == []
    assert unavailable_reasons([{"kind": "overview", "status": "no_evidence"}]) == ["knowledge_unavailable"]
    assert unavailable_reasons([{"kind": "booking", "chat_feature_status": "not_available"}]) == ["booking_unavailable"]
    assert unavailable_reasons([{"kind": "support", "sub_intent": "order_support", "order_lookup_available": False}]) == ["support_case_unavailable"]
    assert unavailable_reasons([{"kind": "visual_search", "status": "no_confident_match"}]) == ["product_image_unavailable"]


def test_invitation_status_is_given_to_the_writer_without_handoff(monkeypatch):
    offer = [{"kind": "consultation_offer", "status": "available", "reasons": ["knowledge_unavailable"]}]
    seen = []

    def generate_content(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Nàng có muốn nhân viên tư vấn thêm không ạ?"}, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    assert "tư vấn thêm" in reply_writer.write_reply("Cho tôi biết thêm", offer, agent="support")
    assert json.loads(seen[0]["contents"])["evidence"] == offer


def test_direct_consultation_survives_classifier_missing_action(monkeypatch, sessions):
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", sub_intent="product_size", confidence=0.8, action_name=None,
    ))
    state = {"session_id": "chat-short", "message": "ok tư vấn đi", "chat_history": []}
    result = graph.classify_intent_node(state)
    assert result["action_name"] == "request_consultation"


def test_contact_request_is_general_but_product_interest_alone_is_not(monkeypatch, sessions):
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.8, action_name="offer_visual_contact",
    ))
    contact = graph.classify_intent_node({
        "session_id": "chat-contact-intent", "message": "Rentzy liên hệ mình nhé", "chat_history": [],
    })
    assert contact["action_name"] == "request_consultation"
    interest = graph.classify_intent_node({
        "session_id": "chat-contact-intent", "message": "Mình thích mẫu này", "chat_history": [],
    })
    assert interest["action_name"] is None


def test_redis_hash_round_trip_keeps_consultation_state(sessions):
    class RedisHash:
        def __init__(self):
            self.rows = {}

        def hset(self, key, mapping):
            self.rows[key] = mapping

        def hgetall(self, key):
            return self.rows.get(key, {})

        def expire(self, key, ttl):
            return True

        def get(self, key):
            return None

    sessions._redis_client = RedisHash()
    sessions.set_consultation_offer("chat-redis", {"reasons": ["product_size_unavailable"]})
    loaded = sessions.get_session("chat-redis")
    assert loaded.pending_consultation_offer["reasons"] == ["product_size_unavailable"]
    sessions.mark_consultation_requested("chat-redis")
    reloaded = sessions.get_session("chat-redis")
    assert reloaded.consultation_requested is True
    assert reloaded.pending_consultation_offer is None
