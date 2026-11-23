"""Chat retrieval uses Qdrant only for policy questions."""

from types import SimpleNamespace

from app.agents.overview import nodes as overview_nodes
from app.agents.support import nodes as support_nodes
from app.core.intents import is_policy_question
from app.graph import dialogue_graph as graph
from app.services.session import SessionService


def test_policy_classifier_keeps_product_price_out_of_policy_index():
    assert not is_policy_question("giá nhiu", "product_price")
    assert not is_policy_question("showroom ở đâu", "showroom_address")
    assert is_policy_question("hoàn cọc thế nào", "deposit_refund")


def test_overview_queries_qdrant_only_for_policy(monkeypatch):
    searches = []

    def fake_search(request):
        searches.append(request)
        return SimpleNamespace(results=[])

    monkeypatch.setattr(overview_nodes.search_service, "search_knowledge", fake_search)
    assert overview_nodes.retrieve_overview_knowledge_node({
        "message": "Showroom ở đâu?", "sub_intent": "showroom_address",
    }) == {"retrieved_chunks": [], "sources": []}
    assert searches == []

    overview_nodes.retrieve_overview_knowledge_node({
        "message": "Chính sách hoàn cọc thế nào?", "sub_intent": "deposit_refund",
    })
    assert len(searches) == 1


def test_support_and_generic_nonpolicy_queries_skip_qdrant(monkeypatch):
    from app.services.search import search_service

    monkeypatch.setattr(search_service, "search_knowledge", lambda _: (_ for _ in ()).throw(AssertionError("no Qdrant")))
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    monkeypatch.setattr(graph, "session_service", SessionService())

    assert support_nodes.retrieve_support_knowledge_node({
        "message": "kiểm tra đơn hàng", "sub_intent": "order_support",
    }) == {"retrieved_chunks": [], "sources": []}
    reply = graph.retrieve_knowledge_node({
        "session_id": "chat-no-policy-index", "message": "showroom ở đâu",
        "intent": "overview", "sub_intent": "showroom_address",
    })
    assert reply["sources"] == []
    assert graph.route_next_step({
        "intent": "overview", "secondary_intents": ["support"],
        "message": "showroom và hotline", "sub_intent": "showroom_address",
        "is_compound": True, "confidence": 1.0,
    }) == "overview_agent"
