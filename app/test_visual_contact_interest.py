"""Visual-search interest must re-offer contact without hijacking product questions."""

from app.core.actions import ActionRequest
from app.graph import dialogue_graph as graph
from app.schemas.chat import SessionState
from app.services import visual_contact_interest as policy
from app.services.action_workflow import action_workflow_service
from app.services.classifier import IntentClassificationResult


def _session(*, products=None, phone=None):
    products = products if products is not None else [{"product_id": "dress-1", "name": "Váy mẫu A"}]
    return SessionState(
        session_id="chat-interest",
        visual_searches=[{"result_type": "exact_match", "products": products, "recommendations": []}],
        product_contexts=[{"source": "visual_search", "created_at": "2026-11-15", "products": products}],
        user_profile={"phone": phone} if phone else {},
        has_contact_info=bool(phone),
    )


def test_standalone_interest_reopens_contact_after_dismissal(monkeypatch):
    session = _session()
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.9, action_name="offer_visual_contact",
    ))

    classified = graph.classify_intent_node({
        "session_id": session.session_id,
        "message": "tôi quan tâm tới váy trước đó",
        "chat_history": [],
    })
    assert classified["action_name"] == "offer_visual_contact"
    result = action_workflow_service.execute(session.session_id, ActionRequest(
        name=classified["action_name"], arguments=classified["action_arguments"], source="llm",
    ))
    assert result.status == "success"
    assert result.data["offer_contact"] is True
    assert session.contact_invited is True
    assert "giá" not in result.reply_message.lower()
    action_output = graph.action_workflow_node({
        "session_id": session.session_id,
        "action_name": classified["action_name"],
        "action_arguments": classified["action_arguments"],
        "confidence": 0.9,
    })
    assert action_output["offer_contact"] is True
    assert action_output["referenced_products"][0]["product_id"] == "dress-1"


def test_short_consultation_after_single_visual_result_opens_contact(monkeypatch):
    session = _session()
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.9, action_name="request_consultation",
    ))

    classified = graph.classify_intent_node({
        "session_id": session.session_id,
        "message": "tư vấn đi",
        "chat_history": [],
    })
    assert classified["action_name"] == "offer_visual_contact"
    result = action_workflow_service.execute(session.session_id, ActionRequest(
        name=classified["action_name"], arguments=classified["action_arguments"], source="llm",
    ))
    assert result.status == "success"
    assert result.data["offer_contact"] is True
    assert result.data["product"]["product_id"] == "dress-1"


def test_short_consultation_does_not_guess_among_products(monkeypatch):
    session = _session(products=[
        {"product_id": "dress-1", "name": "Váy mẫu A"},
        {"product_id": "dress-2", "name": "Váy mẫu B"},
    ])
    assert policy.visual_interest_product(session, "tư vấn đi") is None
    assert policy.visual_interest_product(session, "tư vấn mẫu thứ 2") is not None


def test_llm_contact_request_without_visual_result_asks_for_sample(monkeypatch):
    session = SessionState(session_id="no-visual")
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.98, action_name="offer_visual_contact",
    ))
    classified = graph.classify_intent_node({
        "session_id": session.session_id, "message": "tư vấn đi", "chat_history": [],
    })
    assert classified["action_name"] is None
    assert graph.route_next_step(classified) == "clarification"
    assert "gửi ảnh" in graph.ask_clarification_node(classified)["reply_message"].lower()


def test_short_consultation_without_visual_is_not_callback(monkeypatch):
    session = SessionState(session_id="no-visual")
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="support", confidence=0.98, action_name="request_consultation",
    ))
    classified = graph.classify_intent_node({
        "session_id": session.session_id, "message": "tư vấn đi", "chat_history": [],
    })
    assert classified["action_name"] is None
    assert graph.route_next_step(classified) == "clarification"


def test_llm_contact_request_with_ambiguous_visual_results_asks_which(monkeypatch):
    session = _session(products=[
        {"product_id": "dress-1", "name": "Váy mẫu A"},
        {"product_id": "dress-2", "name": "Váy mẫu B"},
    ])
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.98, action_name="offer_visual_contact",
    ))
    classified = graph.classify_intent_node({
        "session_id": session.session_id, "message": "tư vấn đi", "chat_history": [],
    })
    assert classified["action_name"] is None
    assert graph.route_next_step(classified) == "clarification"
    assert "mẫu nào" in graph.ask_clarification_node(classified)["reply_message"].lower()


def test_short_consultation_does_not_reuse_old_visual_context(monkeypatch):
    session = _session()
    session.product_contexts.append({
        "source": "text_product_search", "created_at": "2026-11-16",
        "products": [{"product_id": "other", "name": "Mẫu khác"}],
    })
    assert policy.visual_interest_product(session, "tư vấn đi") is None
    assert policy.visual_interest_product(session, "tư vấn mẫu váy trước đó") is not None


def test_interest_plus_detail_question_remains_product_query(monkeypatch):
    session = _session()
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.9, action_name="offer_visual_contact",
    ))

    classified = graph.classify_intent_node({
        "session_id": session.session_id,
        "message": "Tôi quan tâm váy trước đó, giá thuê bao nhiêu?",
        "chat_history": [],
    })
    assert classified["action_name"] is None
    assert policy.visual_interest_product(session, "Tư vấn mẫu này giá thuê bao nhiêu?") is None


def test_interest_requires_one_visual_product_even_with_existing_contact(monkeypatch):
    message = "tôi quan tâm tới váy trước đó"
    assert policy.visual_interest_product(SessionState(session_id="empty"), message) is None
    assert policy.visual_interest_product(_session(phone="0901234567"), message)["product_id"] == "dress-1"
    assert policy.visual_interest_product(_session(products=[
        {"product_id": "a", "name": "Váy A"},
        {"product_id": "b", "name": "Váy B"},
    ]), message) is None
    assert policy.visual_interest_product(_session(), "Các gói membership có gì?") is None


def test_second_visual_consultation_with_saved_contact_uses_latest_product_without_form(monkeypatch):
    session = _session(phone="0901234567")
    second = {"product_id": "dress-2", "name": "Váy mẫu B"}
    session.visual_searches.append({"result_type": "exact_match", "products": [second], "recommendations": []})
    session.product_contexts.append({"source": "visual_search", "created_at": "2026-11-16", "products": [second]})
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.98, action_name="offer_visual_contact",
    ))

    message = "tư vấn về mẫu này luôn đi"
    prepared = graph.preprocess_input_node({"session_id": session.session_id, "message": message})
    assert prepared["referenced_products"][0]["product_id"] == "dress-2"
    classified = graph.classify_intent_node({"session_id": session.session_id, "message": message, **prepared})
    assert classified["action_name"] == "offer_visual_contact"
    assert graph.route_next_step(classified) == "action_workflow"

    result = graph.action_workflow_node({"session_id": session.session_id, "message": message, **prepared, **classified})
    assert result["offer_contact"] is False
    assert result["referenced_products"][0]["product_id"] == "dress-2"
    assert session.focused_product["product_id"] == "dress-2"
    assert session.contact_invited is False
    assert "thông tin liên hệ" in result["reply_message"].lower()


def test_interest_is_independent_of_drive_connection():
    assert policy.visual_interest_product(_session(), "tôi quan tâm tới váy trước đó") is not None


def test_drive_disconnected_does_not_block_grounded_contact_offer(monkeypatch):
    from app.services import drive_oauth

    session = _session()
    monkeypatch.setattr(drive_oauth, "ready", lambda: False)
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.98, action_name="offer_visual_contact",
    ))

    decision = graph.classify_intent_node({
        "session_id": session.session_id, "message": "vậy tư vấn đi", "chat_history": [],
    })
    assert decision["action_name"] == "offer_visual_contact"
    assert graph.action_workflow_node({"session_id": session.session_id, **decision})["offer_contact"] is True


def test_ambiguous_consultation_resumes_after_explicit_product_choice(monkeypatch):
    session = _session(products=[
        {"product_id": "dress-1", "name": "Váy mẫu A"},
        {"product_id": "dress-2", "name": "Váy mẫu B"},
    ])
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.98, action_name="offer_visual_contact",
    ))

    first = graph.classify_intent_node({
        "session_id": session.session_id, "message": "vậy tư vấn đi", "chat_history": [],
    })
    assert first["action_name"] is None
    assert session.pending_visual_selection == ["dress-1", "dress-2"]

    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", confidence=0.98, action_name=None,
    ))
    message = "mẫu thứ 2"
    prepared = graph.preprocess_input_node({"session_id": session.session_id, "message": message})
    second = graph.classify_intent_node({
        "session_id": session.session_id, "message": message, **prepared,
    })
    assert second["action_name"] == "offer_visual_contact"
    assert session.pending_visual_selection == []
    result = graph.action_workflow_node({"session_id": session.session_id, **second})
    assert result["offer_contact"] is True
    assert result["referenced_products"][0]["product_id"] == "dress-2"


def test_only_recorded_fashion_result_can_trigger_reoffer(monkeypatch):
    session = _session()
    session.product_contexts.append({
        "source": "visual_search",
        "created_at": "2026-11-16",
        "products": [{"product_id": "unverified", "name": "Váy mẫu khác"}],
    })
    assert policy.visual_interest_product(session, "tôi quan tâm tới váy trước đó") is not None
    assert policy.visual_interest_product(session, "tôi quan tâm tới váy trước đó")["product_id"] == "dress-1"
