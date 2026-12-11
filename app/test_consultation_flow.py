"""Consultation invitation, consent and contact capture regressions."""

from tests.redis_fake import RedisFake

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
    assert first["suggested_options"] == ["Đồng ý tư vấn", "Chưa cần"]
    assert first["reply_message"] == reply_writer.SAFE_REPLY_FALLBACK
    assert first["reply_error"] == "reply_generation_failed"
    assert first["offer_contact"] is False
    assert sessions.get_session("chat-offer").pending_consultation_offer

    second = turn_orchestrator.run_turn_tasks(
        "chat-offer", "đồng ý tư vấn",
        lambda _: pytest.fail("Consent must not be reclassified as product facts"),
    )
    assert second["require_contact_info"] is True
    assert second["reply_message"] == reply_writer.SAFE_REPLY_FALLBACK
    assert second["reply_error"] == "reply_generation_failed"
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


def test_product_consultation_uses_selected_product_facts_not_latest_question(monkeypatch, sessions):
    from app.services import rentzy_catalog

    lavie = {
        "product_id": "10879",
        "name": "LAVIE20* - Đầm ngắn tà dài La Tierra Missa kem",
        "rental_price": 2190000,
        "available_sizes": ["S+"],
    }
    josep = {
        "product_id": "6426",
        "name": "JOSEP10 - Đầm lưới kiểu xẻ tà",
        "rental_price": 520000,
        "available_sizes": ["M"],
    }
    session = sessions.get_session("chat-selected-product")
    session.product_contexts = [
        {"source": "visual_search", "products": [lavie, josep]},
    ]
    session.visual_searches = [{
        "result_type": "no_confident_match", "products": [],
        "recommendations": [lavie, josep],
    }]
    session.asked_products = [lavie, josep]
    sessions.save_session(session)

    monkeypatch.setattr(turn_orchestrator, "plan_turn_tasks", lambda *_, **__: (
        [turn_orchestrator.TurnTask("tôi chọn mẫu đầu lavie, tư vấn đi")], False,
    ))
    monkeypatch.setattr(
        rentzy_catalog.rentzy_catalog_service,
        "get_product_by_id",
        lambda product_id: pytest.fail("consultation selection must not fetch product detail"),
    )
    captured = {}

    def write(**kwargs):
        captured.update(json.loads(kwargs["contents"]))
        return SimpleNamespace(text=json.dumps({
            "reply_message": "Dạ, em đã ghi nhận mẫu LAVIE20*. Biểu mẫu liên hệ đang hiển thị để mình cung cấp thông tin ạ.",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", write)

    result = turn_orchestrator.run_turn_tasks(
        session.session_id,
        "vậy tôi chọn mẫu đầu lavie. tư vấn đi",
        lambda _: {
            "intent": "product",
            "sub_intent": "general",
            "handled_by": "action_workflow",
            "action_name": "offer_visual_contact",
            "referenced_products": [lavie],
            "require_contact_info": True,
            "offer_contact": True,
            "reply_evidence": {
                "kind": "action_result",
                "action_name": "offer_visual_contact",
                "status": "requires_information",
                "response_code": "VISUAL_CONTACT_INFO_REQUIRED",
                "missing_fields": ["phone"],
                "data": {"offer_contact": True, "product": {
                    "product_id": "10879", "name": lavie["name"],
                }},
                "available_actions": [],
            },
        },
        record_asked=lambda *_, **__: None,
    )

    evidence = captured["evidence"]
    assert [item["kind"] for item in evidence] == ["action_result", "product_facts"]
    selected = evidence[1]
    assert selected["purpose"] == "consultation_selection"
    assert selected["facts"][0]["product_id"] == "10879"
    assert selected["facts"][0]["price_current"] is None
    assert selected["facts"][0]["price_displayed"] == 2190000
    assert selected["facts"][0]["sizes_current"] == []
    assert selected["facts"][0]["sizes_displayed"] == ["S+"]
    assert "300.000" not in result["reply_message"]
    assert result["require_contact_info"] is True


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
    assert response.reply_message == reply_writer.SAFE_REPLY_FALLBACK
    assert response.reply_error == "reply_generation_failed"
    assert len(queued) == 1
    assert sessions.get_session("chat-typed-phone").consultation_requested is True


def test_typed_phone_passes_completed_action_facts_to_reply_writer(monkeypatch, sessions):
    session = sessions.get_session("chat-typed-phone-evidence")
    session.pending_action = PendingAction(name="request_consultation", source="heuristic", missing_fields=["phone"])
    sessions.save_session(session)
    monkeypatch.setattr(consultation_export, "enqueue_contact", lambda *_, **__: None)
    result = customer_identity.customer_identity_service.process_message("chat-typed-phone-evidence", "0901234567")
    assert result.handled is True
    assert result.action_evidence["kind"] == "action_result"
    assert result.action_evidence["action_name"] == "request_consultation"
    assert result.action_evidence["status"] == "success"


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
    RedisHash = RedisFake

    sessions._redis_client = RedisHash()
    sessions.set_consultation_offer("chat-redis", {"reasons": ["product_size_unavailable"]})
    loaded = sessions.get_session("chat-redis")
    assert loaded.pending_consultation_offer["reasons"] == ["product_size_unavailable"]
    sessions.mark_consultation_requested("chat-redis")
    reloaded = sessions.get_session("chat-redis")
    assert reloaded.consultation_requested is True
    assert reloaded.pending_consultation_offer is None


def test_booking_request_offers_consultation_and_consent_opens_form(monkeypatch, sessions):
    from app.agents.booking.nodes import generate_booking_response_node

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(
        RuntimeError("provider unavailable")
    ))
    booking = generate_booking_response_node({"booking_type": "rental_booking", "collect_evidence": True})
    first = turn_orchestrator.run_turn_tasks(
        "chat-rental-booking", "Làm sao để đặt thuê",
        lambda _: {**booking, "intent": "booking"},
    )
    assert first["suggested_options"] == ["Đồng ý tư vấn", "Chưa cần"]
    assert sessions.get_session("chat-rental-booking").pending_consultation_offer

    second = turn_orchestrator.run_turn_tasks(
        "chat-rental-booking", "Đồng ý tư vấn",
        lambda _: pytest.fail("Consent should use the pending consultation offer"),
    )
    assert second["require_contact_info"] is True
    assert sessions.get_session("chat-rental-booking").pending_action.name == "request_consultation"


def test_other_membership_packages_query_opens_contact_form_and_accepts_contact(monkeypatch, sessions):
    from app.agents.overview.nodes import generate_overview_response_node
    from app.services.consultation_flow import is_asking_other_membership_options

    assert is_asking_other_membership_options("còn gói nào khác không") is True
    assert is_asking_other_membership_options("không còn gói nào khác à") is True
    assert is_asking_other_membership_options("chỉ có vậy thôi à") is True
    assert is_asking_other_membership_options("so sánh các gói khác nhau thế nào") is False

    seen_prompts = []

    def fake_write(**kwargs):
        seen_prompts.append(json.loads(kwargs["contents"]))
        return SimpleNamespace(text=json.dumps({
            "reply_message": "Dạ, hiện tại Rentzy chỉ có các gói ưu đãi đã nêu trên, chưa có gói nào khác ạ. Bạn có thể để lại thông tin để Rentzy tư vấn thêm nhé.",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", fake_write)
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_, **__: True)
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_, **__: None)

    sid = "chat-other-membership"
    sessions.save_session(sessions.get_session(sid))
    sessions.add_message(sid, role="user", content="Rentzy có gói nào?", intent="overview")
    sessions.add_message(
        sid,
        role="assistant",
        content="Dạ, Rentzy hiện có Gói 3.900.000đ, Gói 4.900.000đ, Gói 9.990.000đ và Gói SPECIAL.",
        intent="overview",
    )

    # 1. Normal membership question keeps contact form closed.
    normal = turn_orchestrator.run_turn_tasks(
        sid,
        "Rentzy có những gói ưu đãi nào?",
        lambda state: {
            "intent": "overview",
            "sub_intent": "membership_info",
            **generate_overview_response_node({
                **state,
                "sub_intent": "membership_info",
                "retrieved_chunks": ["Gói 3.900.000đ, 4.900.000đ, 9.990.000đ, SPECIAL"],
                "collect_evidence": True,
            }),
        },
        record_asked=lambda *_, **__: None,
    )
    assert normal["require_contact_info"] is False
    assert sessions.get_session(sid).pending_action is None

    # 2. Follow-up asking for other packages confirms no extra packages and opens contact form.
    follow_up = turn_orchestrator.run_turn_tasks(
        sid,
        "không còn gói nào khác à",
        lambda state: {
            "intent": "overview",
            "sub_intent": "membership_info",
            **generate_overview_response_node({
                **state,
                "sub_intent": "membership_info",
                "retrieved_chunks": ["Gói 3.900.000đ, 4.900.000đ, 9.990.000đ, SPECIAL"],
                "collect_evidence": True,
            }),
        },
        record_asked=lambda *_, **__: None,
    )
    assert follow_up["require_contact_info"] is True
    assert sessions.get_session(sid).pending_action.name == "request_consultation"
    assert sessions.get_session(sid).pending_action.status == "waiting_for_information"
    overview_ev = next(item for item in seen_prompts[-1]["evidence"] if item["kind"] == "overview")
    assert overview_ev["asking_other_options"] is True
    assert overview_ev["other_packages_available"] is False
    assert overview_ev["already_answered_recently"] is True

    # 3. Submitting contact form succeeds cleanly (200 flow, not 409).
    contact_res = chat_api.submit_visual_contact(
        ChatContactRequest(session_id=sid, phone="0901234567", name="Linh"),
        x_rentzy_session_token="token-ok",
    )
    assert contact_res.accepted is True
    assert contact_res.masked_phone == "0901***567"

    # 4. Once contact info exists, asking again does not reopen the form.
    after_contact = turn_orchestrator.run_turn_tasks(
        sid,
        "còn gói nào khác không",
        lambda state: {
            "intent": "overview",
            "sub_intent": "membership_info",
            **generate_overview_response_node({
                **state,
                "sub_intent": "membership_info",
                "retrieved_chunks": ["Gói 3.900.000đ, 4.900.000đ, 9.990.000đ, SPECIAL"],
                "collect_evidence": True,
            }),
        },
        record_asked=lambda *_, **__: None,
    )
    assert after_contact["require_contact_info"] is False


def test_explicit_form_requests_open_contact_form_even_if_misclassified(monkeypatch, sessions):
    from pathlib import Path
    from app.core.contact_policy import is_direct_support_request
    from app.services.agent_instructions import OVERVIEW_SYSTEM_INSTRUCTION

    assert is_direct_support_request("Xin biểu mẫu") is True
    assert is_direct_support_request("Tôi xin biểu mẫu") is True
    assert is_direct_support_request("Cho tôi gửi form tư vấn") is True
    assert is_direct_support_request("không cần biểu mẫu") is False
    assert is_direct_support_request("biểu mẫu gồm những gì?") is False
    assert consultation_decision("Tôi xin biểu mẫu") == "accepted"
    assert consultation_decision("Xin biểu mẫu") == "accepted"
    assert "tuyệt đối không tự bảo bạn điền biểu mẫu" in OVERVIEW_SYSTEM_INSTRUCTION.lower()

    widget_src = Path(__file__).resolve().parents[1].joinpath("static/js/rentzy-widget.js").read_text(encoding="utf-8")
    assert "để mình tìm mẫu" not in widget_src
    assert "hỏi mình ngay" not in widget_src

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, biểu mẫu liên hệ đang mở để bạn điền thông tin nhé."}, ensure_ascii=False)
    ))
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "validate_session_token", lambda *_, **__: True)
    monkeypatch.setattr(chat_api, "enqueue_contact", lambda *_, **__: None)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_, **__: None)

    sid = "chat-explicit-form"
    sessions.save_session(sessions.get_session(sid))

    # Case A: Classifier misclassifies "Xin biểu mẫu" as booking -> backend still routes to request_consultation.
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="booking", sub_intent="membership_enrollment", confidence=0.95,
        need_clarification=True, action_name=None,
    ))
    classified = graph.classify_intent_node({"session_id": sid, "message": "Xin biểu mẫu", "chat_history": []})
    assert classified["action_name"] == "request_consultation"
    assert classified["need_clarification"] is False
    assert graph.route_next_step({**classified, "message": "Xin biểu mẫu", "is_greeting": False}) == "action_workflow"

    executed = graph.tool_execution_node({**classified, "session_id": sid, "collect_evidence": True})
    assert executed["require_contact_info"] is True
    assert sessions.get_session(sid).pending_action.name == "request_consultation"

    # Case B: Pending consultation offer active + user writes "Tôi xin biểu mẫu" -> accepted directly without product clarification.
    sid2 = "chat-explicit-form-pending"
    sessions.save_session(sessions.get_session(sid2))
    sessions.set_consultation_offer(sid2, {"reasons": ["booking_unavailable"]})
    reply = turn_orchestrator.run_turn_tasks(
        sid2,
        "Tôi xin biểu mẫu",
        lambda _: pytest.fail("Should resolve directly via consultation_decision"),
        record_asked=lambda *_, **__: None,
    )
    assert reply["require_contact_info"] is True
    assert sessions.get_session(sid2).pending_action.name == "request_consultation"

    contact_res = chat_api.submit_visual_contact(
        ChatContactRequest(session_id=sid2, phone="0901234567", name="An"),
        x_rentzy_session_token="token-ok",
    )
    assert contact_res.accepted is True


def test_arbitrary_paraphrased_form_requests_use_llm_semantics_without_fixed_keywords(monkeypatch, sessions):
    seen_histories = []

    def fake_classify(message, chat_history=None, **_kwargs):
        seen_histories.append((message, chat_history))
        return IntentClassificationResult(
            intent="support",
            sub_intent="human_agent",
            confidence=0.95,
            need_clarification=False,
            action_name="request_consultation",
            classification_status="success",
        )

    monkeypatch.setattr(graph.intent_classifier, "classify", fake_classify)
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, biểu mẫu đang mở để bạn điền số điện thoại nhé."}, ensure_ascii=False)
    ))

    # 1. Paraphrase containing zero fixed keywords ("tư vấn", "liên hệ", "biểu mẫu", "form", "nhân viên").
    sid = "chat-freeform-paraphrase"
    sessions.save_session(sessions.get_session(sid))
    classified = graph.classify_intent_node({
        "session_id": sid,
        "message": "Cho mình chỗ nhập số điện thoại đi",
        "chat_history": [],
    })
    assert classified["action_name"] == "request_consultation"
    assert classified["tool_user_confirmed"] is True
    assert graph.route_next_step({**classified, "message": "Cho mình chỗ nhập số điện thoại đi", "is_greeting": False}) == "action_workflow"

    executed = graph.tool_execution_node({**classified, "session_id": sid, "collect_evidence": True})
    assert executed["require_contact_info"] is True
    assert sessions.get_session(sid).pending_action.name == "request_consultation"

    # 2. Free-form acceptance when pending_consultation_offer was active propagates backend context to classifier.
    sid2 = "chat-freeform-pending"
    sessions.save_session(sessions.get_session(sid2))
    sessions.set_consultation_offer(sid2, {"reasons": ["booking_unavailable"]})
    reply = turn_orchestrator.run_turn_tasks(
        sid2,
        "Mở khung điền thông tin giúp chị đi",
        graph.dialogue_graph.invoke,
        record_asked=lambda *_, **__: None,
    )
    assert reply["require_contact_info"] is True
    assert seen_histories[-1][1][-1]["context"]["has_pending_consultation_offer"] is True
