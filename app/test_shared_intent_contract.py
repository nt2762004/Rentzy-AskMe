"""Supervisor owns natural-language classification; agents consume its decision."""

import importlib
import json

import pytest

from app.agents.booking.nodes import analyze_booking_query_node
from app.agents.overview.nodes import analyze_overview_query_node
from app.agents.product.nodes import analyze_product_query_node
from app.agents.support.nodes import analyze_support_query_node
from app.services.classifier import IntentClassifierService
from app.services.classifier import IntentClassificationResult
from app.services.llm import llm_service


@pytest.mark.parametrize(("module_name", "key", "sub_intent", "message"), [
    ("overview", "sub_intent", "membership_info", "địa chỉ showroom"),
    ("product", "sub_intent", "image_inquiry", "tìm váy mới"),
    ("booking", "booking_type", "membership_enrollment", "đặt thuê váy"),
    ("support", "sub_intent", "complaint", "cho tôi hotline"),
])
def test_agent_receives_supervisor_sub_intent(monkeypatch, module_name, key, sub_intent, message):
    module = importlib.import_module(f"app.agents.{module_name}.graph")
    captured = {}

    class GraphStub:
        def invoke(self, state):
            captured.update(state)
            return {"reply_message": "ok", "sources": [], "suggest_sales": False,
                    "suggested_options": None, "need_clarification": False,
                    "sub_intent": state["sub_intent"]}

    graph_name = f"{module_name}_graph"
    monkeypatch.setattr(module, graph_name, GraphStub())
    module.run({"session_id": "s", "message": message, "classification_status": "success",
                "sub_intent": sub_intent})
    assert captured["sub_intent"] == sub_intent
    assert captured["classification_status"] == "success"

    state = {"message": message, "classification_status": "success", "sub_intent": sub_intent}
    analyzer = {
        "overview": analyze_overview_query_node,
        "product": analyze_product_query_node,
        "booking": analyze_booking_query_node,
        "support": analyze_support_query_node,
    }[module_name]
    assert analyzer(state)[key] == sub_intent


def test_classifier_normalizes_sub_intent_without_second_llm_call(monkeypatch):
    calls = []

    class Response:
        text = json.dumps({"intent": "overview", "sub_intent": "not_real",
                           "confidence": 0.95, "need_clarification": False})

    monkeypatch.setattr(llm_service, "generate_content",
                        lambda **kwargs: calls.append(kwargs) or Response())
    result = IntentClassifierService().classify("Gói thành viên có gì?")
    assert result.intent == "overview"
    assert result.sub_intent == "general"
    assert len(calls) == 1


def test_classifier_accepts_valid_domain_sub_intent(monkeypatch):
    class Response:
        text = json.dumps({"intent": "booking", "sub_intent": "membership_enrollment",
                           "confidence": 0.95})

    monkeypatch.setattr(llm_service, "generate_content", lambda **kwargs: Response())
    result = IntentClassifierService().classify("Tôi muốn đăng ký gói thành viên")
    assert result.sub_intent == "membership_enrollment"


def test_compound_question_cannot_be_hijacked_by_single_action(monkeypatch):
    class Response:
        text = json.dumps({"intent": "overview", "sub_intent": "showroom_address",
                           "secondary_intents": ["product"], "is_compound": True,
                           "action_name": "get_showroom_address", "confidence": 0.96})

    monkeypatch.setattr(llm_service, "generate_content", lambda **kwargs: Response())
    result = IntentClassifierService().classify("Showroom ở đâu và mẫu này giá bao nhiêu?")
    assert result.is_compound is True
    assert result.action_name is None
    assert result.sub_intent == "showroom_address"


def test_invalid_llm_json_does_not_trigger_keyword_intent(monkeypatch):
    class Response:
        text = "not json"

    monkeypatch.setattr(llm_service, "generate_content", lambda **kwargs: Response())
    result = IntentClassifierService().classify("gói thành viên")
    assert result.classification_status == "service_unavailable"
    assert result.action_name is None


def test_supervisor_passes_backend_context_once_without_pii(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.schemas.chat import SessionState

    session = SessionState(
        session_id="intent-context",
        visual_searches=[{"products": [{"product_id": "p-1"}]}],
        product_contexts=[{"source": "visual_search", "products": [{"product_id": "p-1"}]}],
        user_profile={"phone": "0901234567"}, has_contact_info=True,
    )
    seen = []
    monkeypatch.setattr(graph.session_service, "get_session", lambda _: session)
    monkeypatch.setattr(graph.session_service, "save_session", lambda _: True)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda message, chat_history=None:
                        seen.append(chat_history) or IntentClassificationResult(
                            intent="product", sub_intent="image_inquiry", confidence=0.95))
    classified = graph.classify_intent_node({"session_id": session.session_id,
                                            "message": "Mẫu này hợp đi tiệc không?", "chat_history": []})
    assert classified["sub_intent"] == "image_inquiry"
    assert len(seen) == 1
    assert "has_visual_result" in seen[0][-1]["content"]
    assert "0901234567" not in seen[0][-1]["content"]


def test_llm_confirmed_interest_does_not_require_keyword(monkeypatch):
    from app.schemas.chat import SessionState
    from app.services import visual_contact_interest as policy

    product = {"product_id": "dress-1", "name": "Mẫu A"}
    session = SessionState(
        session_id="interest", visual_searches=[{"products": [product]}],
        product_contexts=[{"source": "visual_search", "products": [product]}],
    )
    assert policy.visual_interest_product(session, "nhờ bên mình xem giúp mẫu này",
                                          intent_confirmed=True)["product_id"] == "dress-1"
    assert policy.visual_interest_product(session, "mẫu này giá bao nhiêu",
                                          intent_confirmed=True) is None
