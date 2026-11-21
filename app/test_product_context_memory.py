"""Displayed catalog products stay separate from the customer's selected product."""

from app.services.product_context import build_product_context, resolve_product_references
from app.services.session import SessionService


def _group(source, *products, turn):
    return build_product_context(
        list(products), source=source, created_at="2026-11-18T12:00:00", turn_index=turn,
    )


def _ids(products):
    return [product["product_id"] for product in products]


def test_second_model_after_two_single_result_image_searches():
    contexts = [
        _group("visual_search", {"product_id": "1001", "name": "First dress"}, turn=1),
        _group("visual_search", {"product_id": "5313", "name": "AZURE1"}, turn=2),
    ]

    result = resolve_product_references("tôi muốn tư vấn mẫu thứ 2", contexts)

    assert result.reason == "ordinal"
    assert _ids(result.referenced_products) == ["5313"]


def test_second_model_within_one_result_group():
    contexts = [_group("visual_search",
        {"product_id": "1001", "name": "First dress"},
        {"product_id": "5313", "name": "Second dress"}, turn=1)]

    result = resolve_product_references("váy số 2", contexts)

    assert _ids(result.referenced_products) == ["5313"]


def test_ambiguous_ordinal_does_not_guess_a_product():
    contexts = [
        _group("visual_search",
            {"product_id": "1001", "name": "First dress"},
            {"product_id": "1002", "name": "Second dress"}, turn=1),
        _group("visual_search", {"product_id": "5313", "name": "Third dress"}, turn=2),
    ]

    ambiguous = resolve_product_references("mẫu thứ 2", contexts)
    latest = resolve_product_references("mẫu thứ 1 trong ảnh vừa gửi", contexts)
    visual_turn = resolve_product_references("ảnh thứ 2", contexts)

    assert not ambiguous.referenced_products
    assert set(_ids(ambiguous.ambiguous_products)) == {"1002", "5313"}
    assert _ids(latest.referenced_products) == ["5313"]
    assert _ids(visual_turn.referenced_products) == ["5313"]


def test_name_and_latest_reference_use_displayed_catalog_only():
    contexts = [
        _group("visual_search", {"product_id": "1001", "name": "First dress"}, turn=1),
        _group("visual_search", {"product_id": "5313", "name": "AZURE1"}, turn=2),
    ]

    assert _ids(resolve_product_references("Tôi hỏi mẫu AZURE1", contexts).referenced_products) == ["5313"]
    assert _ids(resolve_product_references("mẫu này giá bao nhiêu", contexts).referenced_products) == ["5313"]
    assert _ids(resolve_product_references("mẫu trước đó", contexts).referenced_products) == ["1001"]
    assert not resolve_product_references("mẫu 9999", contexts).referenced_products


def test_session_keeps_each_display_group_without_automatic_focus(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    session_id = "chat-product-memory"
    first = {"product_id": "1001", "name": "First dress"}
    second = {"product_id": "5313", "name": "Second dress"}

    service.add_product_context(session_id, [first], source="visual_search")
    service.add_product_context(session_id, [second], source="visual_search")
    session = service.get_session(session_id)

    assert [group["turn_index"] for group in session.product_contexts] == [1, 2]
    assert [_ids(group["products"]) for group in session.product_contexts] == [["1001"], ["5313"]]
    assert session.focused_product is None

    service.set_focused_product(session_id, {"product_id": "not-displayed"})
    assert service.get_session(session_id).focused_product is None
    service.set_focused_product(session_id, {"product_id": "5313"})
    assert service.get_session(session_id).focused_product["product_id"] == "5313"
    assert len(service.get_session(session_id).product_contexts) == 2

    service.add_product_context(session_id, [{"product_id": "7001", "name": "Another dress"}], source="text_product_search")
    assert service.get_session(session_id).focused_product is None
    assert len(service.get_session(session_id).product_contexts) == 3


def test_product_agent_stores_every_card_but_focuses_only_explicit_selection(monkeypatch):
    from app.graph import dialogue_graph as graph

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(graph.product, "run", lambda _: {
        "products": [{"product_id": "1001", "name": "Matched dress"}],
        "recommendation_products": [{"product_id": "5313", "name": "Suggested dress"}],
    })
    session_id = "chat-product-cards"
    graph.product_agent_node({
        "session_id": session_id, "referenced_products": [], "ambiguous_products": [],
    })
    current = service.get_session(session_id)
    assert _ids(current.product_contexts[0]["products"]) == ["1001", "5313"]
    assert [item["display_kind"] for item in current.product_contexts[0]["products"]] == [
        "matched", "recommendation",
    ]
    assert current.focused_product is None

    selected = resolve_product_references("mẫu thứ 2", current.product_contexts)
    monkeypatch.setattr(graph.product, "run", lambda _: {"products": []})
    graph.product_agent_node({
        "session_id": session_id,
        "referenced_products": list(selected.referenced_products),
        "ambiguous_products": [],
    })
    assert service.get_session(session_id).focused_product["product_id"] == "5313"


def test_second_image_followup_reaches_product_inquiry_not_generic_menu(monkeypatch):
    from app.agents.product.nodes import analyze_product_query_node
    from app.graph import dialogue_graph as graph

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    session_id = "chat-second-image"
    service.add_product_context(session_id, [{"product_id": "1001", "name": "First dress"}], source="visual_search")
    service.add_product_context(session_id, [{"product_id": "5313", "name": "AZURE1"}], source="visual_search")

    message = "tôi muốn tư vấn mẫu thứ 2"
    prepared = graph.preprocess_input_node({"session_id": session_id, "message": message})
    analyzed = analyze_product_query_node({**prepared, "message": message})

    assert _ids(prepared["referenced_products"]) == ["5313"]
    assert analyzed["sub_intent"] == "image_inquiry"
    assert analyzed["need_clarification"] is False


def test_displayed_groups_survive_session_reload(monkeypatch):
    class HashStore:
        def __init__(self):
            self.data = {}

        def hgetall(self, key):
            return self.data.get(key, {})

        def hset(self, key, mapping):
            self.data[key] = dict(mapping)

        def expire(self, key, seconds):
            return True

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    redis = HashStore()
    writer = SessionService()
    writer._redis_client = redis
    writer.add_product_context("chat-reloaded", [{"product_id": "1001", "name": "First"}], source="visual_search")
    writer.add_product_context("chat-reloaded", [{"product_id": "5313", "name": "Second"}], source="visual_search")
    writer.set_pending_visual_selection("chat-reloaded", ["1001", "5313"])

    reader = SessionService()
    reader._redis_client = redis
    restored = reader.get_session("chat-reloaded")

    assert [_ids(group["products"]) for group in restored.product_contexts] == [["1001"], ["5313"]]
    assert restored.focused_product is None
    assert restored.pending_visual_selection == ["1001", "5313"]
    assert _ids(resolve_product_references("mẫu thứ 2", restored.product_contexts).referenced_products) == ["5313"]


def test_grounded_price_uses_catalog_value_without_llm_or_generic_range(monkeypatch):
    from app.agents.product.nodes import generate_product_response_node, retrieve_product_knowledge_node
    from app.services.llm import llm_service

    monkeypatch.setattr(llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(AssertionError("LLM not needed")))
    state = {
        "message": "mẫu này giá thuê nhiêu vậy",
        "sub_intent": "product_price",
        "referenced_products": [{"product_id": "10879", "name": "LAVIE20", "rental_price": 2190000}],
    }
    assert retrieve_product_knowledge_node(state)["retrieved_chunks"] == []
    reply = generate_product_response_node(state)["reply_message"]
    assert "2.190.000đ" in reply
    assert "200k" not in reply
    assert "gửi" not in reply.lower()
