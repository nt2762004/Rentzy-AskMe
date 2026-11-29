"""Displayed catalog products stay separate from the customer's selected product."""

import json
from types import SimpleNamespace

from app.services.product_context import build_product_context, resolve_product_references, is_product_image_request
from app.services.session import SessionService


def _group(source, *products, turn):
    return build_product_context(
        list(products), source=source, created_at="2026-11-18T12:00:00", turn_index=turn,
    )


def _ids(products):
    return [product["product_id"] for product in products]


def _model_reply(message):
    return SimpleNamespace(text=json.dumps({"reply_message": message}, ensure_ascii=False))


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


def test_ordinals_use_display_order_and_explicit_visual_scope():
    contexts = [
        _group("visual_search",
            {"product_id": "1001", "name": "First dress"},
            {"product_id": "1002", "name": "Second dress"}, turn=1),
        _group("visual_search", {"product_id": "5313", "name": "Third dress"}, turn=2),
    ]

    second = resolve_product_references("mẫu thứ 2", contexts)
    latest = resolve_product_references("mẫu thứ 1 trong ảnh vừa gửi", contexts)
    visual_turn = resolve_product_references("ảnh thứ 2", contexts)

    assert _ids(second.referenced_products) == ["1002"]
    assert _ids(latest.referenced_products) == ["5313"]
    assert _ids(visual_turn.referenced_products) == ["5313"]


def test_four_positions_and_duplicate_product_displays():
    contexts = [
        _group("visual_search", {"product_id": "1", "name": "A"}, {"product_id": "2", "name": "B"}, turn=1),
        _group("visual_search", {"product_id": "1", "name": "A"}, {"product_id": "4", "name": "D"}, turn=2),
    ]
    assert _ids(resolve_product_references("mẫu đầu", contexts).referenced_products) == ["1"]
    assert _ids(resolve_product_references("mẫu 2", contexts).referenced_products) == ["2"]
    assert _ids(resolve_product_references("mẫu 3", contexts).referenced_products) == ["1"]
    assert _ids(resolve_product_references("mẫu 4", contexts).referenced_products) == ["4"]
    assert _ids(resolve_product_references("mẫu thứ 2 trong ảnh thứ 2", contexts).referenced_products) == ["4"]
    assert len(resolve_product_references("ảnh thứ 2", contexts).ambiguous_products) == 2
    assert resolve_product_references("mẫu 5", contexts).reason == "unresolved_ordinal"


def test_unique_code_prefix_and_ambiguous_prefix():
    contexts = [
        _group("visual_search", {"product_id": "9049", "name": "MONT25 - Nude"}, turn=1),
        _group("visual_search", {"product_id": "8517", "name": "DATT63 - Yellow"}, turn=2),
    ]
    assert _ids(resolve_product_references("mẫu có mã là mon cơ", contexts).referenced_products) == ["9049"]
    contexts.append(_group("visual_search", {"product_id": "99", "name": "MONT30 - Blue"}, turn=3))
    assert len(resolve_product_references("mã mon", contexts).ambiguous_products) == 2


def test_informal_code_stem_selects_displayed_recommendation():
    contexts = [_group("visual_recommendation",
        {"product_id": "6426", "name": "JOSEP10 - Đầm lưới", "display_kind": "recommendation"},
        {"product_id": "10879", "name": "LAVIE20* - Đầm ngắn tà dài", "display_kind": "recommendation"},
        {"product_id": "4090", "name": "Áo croptop cúp ngực", "display_kind": "recommendation"},
        turn=1)]
    selected = resolve_product_references("mẫu lavie kia giống ảnh hơn", contexts)
    assert _ids(selected.referenced_products) == ["10879"]
    assert selected.referenced_products[0]["display_kind"] == "recommendation"
    assert _ids(resolve_product_references("lavie kia", contexts).referenced_products) == ["10879"]


def test_informal_code_prefix_never_guesses_between_distinct_models():
    contexts = [_group("visual_recommendation",
        {"product_id": "10879", "name": "LAVIE20 - Dress"},
        {"product_id": "10880", "name": "LAVIE21 - Dress"}, turn=1)]
    resolution = resolve_product_references("mẫu lavie kia", contexts)
    assert not resolution.referenced_products
    assert _ids(resolution.ambiguous_products) == ["10879", "10880"]


def test_selected_recommendation_is_reference_evidence_not_new_search():
    from app.agents.product.nodes import generate_product_response_node

    selected = {"product_id": "10879", "name": "LAVIE20* - Dress", "display_kind": "recommendation"}
    result = generate_product_response_node({
        "message": "mẫu lavie kia giống ảnh hơn",
        "sub_intent": "image_inquiry",
        "collect_evidence": True,
        "referenced_products": [selected],
        "products": [],
    })
    assert result["reply_evidence"] == {
        "kind": "product_reference", "status": "found", "products": [selected],
    }
    assert result["need_clarification"] is False


def test_recommendation_followup_resolves_from_session_without_full_code(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.agents.product.nodes import analyze_product_query_node, generate_product_response_node

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context("chat-recommendation-followup", [
        {"product_id": "6426", "name": "JOSEP10 - Dress", "display_kind": "recommendation"},
        {"product_id": "10879", "name": "LAVIE20* - Dress", "display_kind": "recommendation"},
    ], source="visual_recommendation")
    message = "mẫu lavie kia giống ảnh hơn"
    prepared = graph.preprocess_input_node({
        "session_id": "chat-recommendation-followup", "message": message,
    })
    analyzed = analyze_product_query_node({
        **prepared, "message": message, "classification_status": "success",
    })
    result = generate_product_response_node({
        **prepared, **analyzed, "message": message, "collect_evidence": True,
        "products": [],
    })
    assert _ids(prepared["referenced_products"]) == ["10879"]
    assert result["reply_evidence"]["kind"] == "product_reference"
    assert _ids(result["reply_evidence"]["products"]) == ["10879"]
    assert len(service.get_session("chat-recommendation-followup").product_contexts) == 1


def test_product_code_correction_preprocess_does_not_crash(monkeypatch):
    from app.graph import dialogue_graph as graph
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context("chat-code-correction", [
        {"product_id": "9049", "name": "MONT25"},
    ], source="visual_search")
    service.set_last_product_fact_request("chat-code-correction", "product_price_size")
    prepared = graph.preprocess_input_node({
        "session_id": "chat-code-correction", "message": "mẫu có mã là mon cơ",
    })
    assert _ids(prepared["referenced_products"]) == ["9049"]
    assert prepared["fact_followup_sub_intent"] == "product_price_size"


def test_image_followup_replays_displayed_card_without_new_context(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.agents.product import nodes
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, thẻ MONT25 đã hiển thị giá 3.000.000đ và size S+; mình chưa xác minh được giá và size hiện tại ạ."
    ))
    card = {
        "product_id": "9049", "name": "MONT25", "rental_price": 3000000,
        "primary_image_url": "https://img.rentzy.vn/mont25.jpg",
        "product_detail_url": "https://rentzy.vn/mont25",
    }
    service.add_product_context("chat-show-image", [card], source="visual_search")
    assert is_product_image_request("cho tôi xem hình mẫu đó")
    assert not is_product_image_request("tìm mẫu bằng ảnh")
    output = graph.dialogue_graph.invoke({
        "session_id": "chat-show-image", "message": "cho tôi xem hình mẫu đó",
    })
    assert output["sub_intent"] == "product_image"
    assert _ids(output["products"]) == ["9049"]
    assert output["products"][0]["primary_image_url"] == card["primary_image_url"]
    assert len(service.get_session("chat-show-image").product_contexts) == 1


def test_chat_api_returns_replayed_image_card(monkeypatch):
    from types import SimpleNamespace
    from app.api.v1 import chat as chat_api
    from app.graph import dialogue_graph as graph
    from app.services import reply_writer
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: _model_reply("Đây là ảnh mẫu bạn hỏi."))
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(chat_api, "session_service", service)
    monkeypatch.setattr(chat_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(chat_api.customer_identity_service, "process_message", lambda *_, **__: SimpleNamespace(
        handled=False, identity_updated=False, message_saved=False, resume_request=None,
        confirmation_prefix="",
    ))
    service.add_product_context("chat-api-image", [{
        "product_id": "9049", "name": "MONT25",
        "primary_image_url": "https://img.rentzy.vn/mont25.jpg",
    }], source="visual_search")
    response = chat_api.chat_with_askme(chat_api.ChatRequest(
        session_id="chat-api-image", message="cho tôi xem hình mẫu đó",
    ), None)
    assert response.products[0]["product_id"] == "9049"
    assert response.products[0]["primary_image_url"] == "https://img.rentzy.vn/mont25.jpg"
    assert len(service.get_session("chat-api-image").product_contexts) == 1


def test_image_followup_asks_when_displayed_cards_are_ambiguous(monkeypatch):
    from app.graph import dialogue_graph as graph
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context("chat-image-ambiguous", [
        {"product_id": "1", "name": "First", "primary_image_url": "https://img.rentzy.vn/1.jpg"},
        {"product_id": "2", "name": "Second", "primary_image_url": "https://img.rentzy.vn/2.jpg"},
    ], source="visual_search")
    output = graph.dialogue_graph.invoke({
        "session_id": "chat-image-ambiguous", "message": "cho tôi xem hình mẫu đó", "collect_evidence": True,
    })
    assert output["need_clarification"] is True
    assert not output.get("products")
    assert len(service.get_session("chat-image-ambiguous").product_contexts) == 1


def test_image_followup_selects_an_explicit_display_position(monkeypatch):
    from app.graph import dialogue_graph as graph
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context("chat-image-position", [
        {"product_id": "1", "name": "First", "primary_image_url": "https://img.rentzy.vn/1.jpg"},
        {"product_id": "2", "name": "Second", "primary_image_url": "https://img.rentzy.vn/2.jpg"},
    ], source="visual_search")
    output = graph.dialogue_graph.invoke({
        "session_id": "chat-image-position", "message": "cho tôi xem hình mẫu thứ 2", "collect_evidence": True,
    })
    assert _ids(output["products"]) == ["2"]
    assert len(service.get_session("chat-image-position").product_contexts) == 1


def test_image_followup_uses_catalog_only_when_snapshot_has_no_image(monkeypatch):
    from app.agents.product import nodes
    card = {"product_id": "9049", "name": "MONT25", "product_detail_url": "https://rentzy.vn/mont25"}
    state = {"sub_intent": "product_image", "referenced_products": [card], "collect_evidence": True}
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "9049", "primary_image_url": "https://img.rentzy.vn/current.jpg",
    })
    available = nodes.generate_product_response_node(state)
    assert available["products"][0]["primary_image_url"] == "https://img.rentzy.vn/current.jpg"
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: (_ for _ in ()).throw(RuntimeError("catalog unavailable")))
    unavailable = nodes.generate_product_response_node(state)
    assert unavailable["products"] == []
    assert unavailable["reply_evidence"]["status"] == "unavailable"
    assert unavailable["reply_evidence"]["detail_url"] == "https://rentzy.vn/mont25"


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
    assert service.get_session(session_id).focused_product is None
    assert len(service.get_session(session_id).product_contexts) == 2

    service.add_product_context(session_id, [{"product_id": "7001", "name": "Another dress"}], source="text_product_search")
    assert service.get_session(session_id).focused_product is None
    assert len(service.get_session(session_id).product_contexts) == 3


def test_product_agent_stores_every_card_without_mutating_session_focus(monkeypatch):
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
    assert service.get_session(session_id).focused_product is None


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


def test_full_visual_cards_survive_session_reload(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    class HashStore:
        def __init__(self):
            self.data = {}
        def hgetall(self, key):
            return self.data.get(key, {})
        def hset(self, key, mapping):
            self.data[key] = dict(mapping)
        def expire(self, key, seconds):
            return True
    store = HashStore()
    writer = SessionService()
    writer._redis_client = store
    card = {
        "product_id": "9049", "name": "MONT25", "brand_name": "MONTSAND",
        "rental_price": 3000000, "available_sizes": ["S+"],
        "description": "Nude dress", "similarity_score": 0.9,
        "primary_image_url": "https://img.rentzy.vn/9049.jpg",
        "product_detail_url": "https://rentzy.vn/product/9049",
    }
    writer.add_message("chat-full-card", role="user", content="giá và size mẫu này")
    writer.add_product_context("chat-full-card", [{**card, "display_kind": "matched"}], source="visual_search")
    writer.record_visual_search("chat-full-card", "similar_match", [card], [])
    writer.record_asked_products("chat-full-card", [card], sub_intent="product_price", task_index=0)
    writer.record_asked_products("chat-full-card", [card], sub_intent="product_size", task_index=1)
    reader = SessionService()
    reader._redis_client = store
    restored = reader.get_session("chat-full-card")
    assert restored.product_contexts[0]["products"][0]["description"] == "Nude dress"
    assert restored.product_contexts[0]["products"][0]["primary_image_url"] == card["primary_image_url"]
    assert [event["task_index"] for event in restored.product_request_events] == [0, 1]
    assert restored.visual_searches[0]["products"][0] == card


def test_corrected_code_keeps_previous_price_and_size_request(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.agents.product import nodes
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, thẻ MONT25 đã hiển thị giá 3.000.000đ và size S+; mình chưa xác minh được giá và size hiện tại ạ."
    ))
    session_id = "chat-corrected-product"
    service.add_product_context(session_id, [{
        "product_id": "9049", "name": "MONT25", "rental_price": 3000000,
        "available_sizes": ["S+"],
    }], source="visual_search")
    service.add_product_context(session_id, [{
        "product_id": "8517", "name": "DATT63", "rental_price": 1480000,
        "available_sizes": ["S+"],
    }], source="visual_search")
    first = "mẫu đầu giá thuê và size như nào vậy"
    prepared = graph.preprocess_input_node({"session_id": session_id, "message": first})
    classified = graph.classify_intent_node({**prepared, "session_id": session_id, "message": first})
    assert _ids(classified["referenced_products"]) == ["9049"]
    assert classified["sub_intent"] == "product_price_size"
    correction = "mẫu có mã là mon cơ"
    prepared = graph.preprocess_input_node({"session_id": session_id, "message": correction})
    classified = graph.classify_intent_node({**prepared, "session_id": session_id, "message": correction})
    assert classified["sub_intent"] == "product_price_size"
    analyzed = nodes.analyze_product_query_node({**classified, "message": correction})
    reply = nodes.generate_product_response_node({**classified, **analyzed, "message": correction})["reply_message"]
    assert "MONT25" in reply and "3.000.000đ" in reply and "S+" in reply
    assert "DATT63" not in reply and "chính sách" not in reply.lower()


def test_price_of_two_displayed_models(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.agents.product import nodes
    from app.services.classifier import IntentClassificationResult
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", sub_intent="product_price", confidence=1.0,
        need_clarification=False, classification_status="success",
    ))
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "MONT25: thẻ đã hiển thị giá 3.000.000đ; mình chưa xác minh giá hiện tại.\n"
        "DATT63: thẻ đã hiển thị giá 1.480.000đ; mình chưa xác minh giá hiện tại."
    ))
    for product_id, name, price in (("9049", "MONT25", 3000000), ("8517", "DATT63", 1480000)):
        service.add_product_context("chat-two-prices", [{"product_id": product_id, "name": name, "rental_price": price}], source="visual_search")
    message = "giá thuê 2 mẫu"
    prepared = graph.preprocess_input_node({"session_id": "chat-two-prices", "message": message})
    classified = graph.classify_intent_node({**prepared, "session_id": "chat-two-prices", "message": message})
    analyzed = nodes.analyze_product_query_node({**classified, "message": message})
    reply = nodes.generate_product_response_node({**classified, **analyzed, "message": message})["reply_message"]
    assert "3.000.000đ" in reply and "1.480.000đ" in reply
    assert "Voucher" not in reply


def test_history_list_is_grounded_and_out_of_range_does_not_reuse_focus(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.agents.product import nodes
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context("chat-history-list", [{"product_id": "1", "name": "First"}], source="visual_search")
    service.add_product_context("chat-history-list", [{"product_id": "2", "name": "Second"}], source="visual_search")
    service.set_focused_product("chat-history-list", {"product_id": "2"})
    message = "các mẫu tôi vừa tra là gì"
    prepared = graph.preprocess_input_node({"session_id": "chat-history-list", "message": message})
    classified = graph.classify_intent_node({**prepared, "session_id": "chat-history-list", "message": message})
    evidence = nodes.generate_product_response_node({**classified, "message": message, "collect_evidence": True})["reply_evidence"]
    assert [item["name"] for item in evidence["products"]] == ["First", "Second"]
    invalid = graph.preprocess_input_node({"session_id": "chat-history-list", "message": "mẫu 9 giá bao nhiêu"})
    assert not invalid["referenced_products"]
    assert invalid["reference_reason"] == "unresolved_ordinal"
    service.add_product_context("chat-history-list", [{"product_id": "3", "name": "Third"}], source="visual_search")
    partial_count = graph.preprocess_input_node({"session_id": "chat-history-list", "message": "giá 2 mẫu"})
    assert partial_count["reference_reason"] == "unresolved_count"
    assert not partial_count["referenced_products"]


def test_grounded_price_is_sent_to_llm_without_generic_range(monkeypatch):
    from app.agents.product.nodes import generate_product_response_node, retrieve_product_knowledge_node
    from app.services.llm import llm_service

    from app.agents.product import nodes
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    monkeypatch.setattr(llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, thẻ LAVIE20 đã hiển thị giá 2.190.000đ; mình chưa xác minh được giá hiện tại ạ."
    ))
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


def test_short_price_followup_uses_only_displayed_visual_card(monkeypatch):
    from app.agents.product import nodes
    from app.graph import dialogue_graph as graph
    from app.services.classifier import IntentClassificationResult

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", sub_intent="product_price", confidence=1.0,
        need_clarification=False, classification_status="success",
    ))
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, thẻ AZURE1 đã hiển thị giá 150.000đ; mình chưa xác minh được giá hiện tại ạ."
    ))
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    from app.services.search import search_service
    monkeypatch.setattr(search_service, "search_knowledge", lambda _: (_ for _ in ()).throw(AssertionError("no Qdrant")))
    session_id = "chat-visual-price"
    service.add_product_context(session_id, [{
        "product_id": "5313", "name": "AZURE1", "rental_price": 150000,
    }], source="visual_search")

    prepared = graph.preprocess_input_node({"session_id": session_id, "message": "giá thuê nhiu"})
    classified = graph.classify_intent_node({**prepared, "session_id": session_id, "message": "giá thuê nhiu"})
    analyzed = nodes.analyze_product_query_node({**classified, "message": "giá thuê nhiu"})
    state = {**classified, **analyzed, "message": "giá thuê nhiu"}
    assert nodes.retrieve_product_knowledge_node(state)["retrieved_chunks"] == []
    assert "150.000đ" in nodes.generate_product_response_node(state)["reply_message"]


def test_price_followup_asks_when_multiple_cards_or_price_missing(monkeypatch):
    from app.agents.product import nodes
    from app.graph import dialogue_graph as graph
    from app.services.classifier import IntentClassificationResult

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", sub_intent="product_price", confidence=1.0,
        need_clarification=False, classification_status="success",
    ))
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Mình chưa xác minh được giá thuê của Third lúc này ạ."
    ))
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    session_id = "chat-multiple-prices"
    service.add_product_context(session_id, [
        {"product_id": "1", "name": "First", "rental_price": 150000},
        {"product_id": "2", "name": "Second", "rental_price": 350000},
    ], source="visual_search")

    prepared = graph.preprocess_input_node({"session_id": session_id, "message": "giá thuê nhiu"})
    classified = graph.classify_intent_node({**prepared, "session_id": session_id, "message": "giá thuê nhiu"})
    state = {**classified, "message": "giá thuê nhiu"}
    analyzed = nodes.analyze_product_query_node(state)
    assert len(classified["ambiguous_products"]) == 2
    assert analyzed["sub_intent"] == "product_reference_ambiguous"
    assert nodes.generate_product_response_node({**state, **analyzed, "collect_evidence": True})["reply_evidence"]["kind"] == "product_reference_ambiguous"

    unknown = {"message": "giá thuê nhiu", "sub_intent": "product_price", "referenced_products": [
        {"product_id": "3", "name": "Third"},
    ]}
    assert nodes.generate_product_response_node({**unknown, "collect_evidence": True})["reply_evidence"]["status"] == "found"


def test_all_product_sub_intents_skip_qdrant(monkeypatch):
    from app.agents.product import nodes
    from app.services.search import search_service

    monkeypatch.setattr(search_service, "search_knowledge", lambda _: (_ for _ in ()).throw(AssertionError("no Qdrant")))
    monkeypatch.setattr(nodes.settings, "ENABLE_PRODUCT_RECOMMENDATIONS", False)
    for sub_intent in (
        "product_search", "product_price", "product_size", "product_price_size",
        "image_inquiry", "image_consultation", "visual_search_guidance",
        "product_reference_ambiguous", "rent_vs_liquidation", "liquidation_items", "general",
    ):
        result = nodes.retrieve_product_knowledge_node({
            "message": "giá nhiu", "sub_intent": sub_intent,
        })
        assert result == {"retrieved_chunks": [], "sources": [], "products": []}


def test_compound_product_question_stays_on_product_agent():
    from app.graph.dialogue_graph import route_next_step

    assert route_next_step({
        "intent": "product",
        "secondary_intents": ["booking"],
        "is_compound": True,
        "confidence": 1.0,
    }) == "product_agent"
    assert route_next_step({
        "intent": "booking",
        "secondary_intents": ["product"],
        "is_compound": True,
        "confidence": 1.0,
    }) == "product_agent"


def test_classifier_outage_keeps_backend_resolved_product_reference(monkeypatch):
    from app.agents.product import nodes
    from app.graph import dialogue_graph as graph
    from app.services.classifier import IntentClassificationResult

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="fallback", confidence=0.0, classification_status="service_unavailable",
        failure_reason="llm_service_unavailable",
    ))
    service.add_product_context("chat-degraded-selection", [{
        "product_id": "7219", "name": "COL15K - Áo khoác cardigan len đỏ",
        "display_kind": "recommendation",
    }], source="visual_recommendation")

    message = "oh thôi vậy tôi chọn mẫu đầu tiên đi"
    prepared = graph.preprocess_input_node({
        "session_id": "chat-degraded-selection", "message": message,
    })
    classified = graph.classify_intent_node({
        **prepared, "session_id": "chat-degraded-selection", "message": message,
    })

    assert classified["intent"] == "product"
    assert classified["classification_status"] == "service_unavailable"
    assert _ids(classified["referenced_products"]) == ["7219"]
    assert graph.route_next_step(classified) == "product_agent"
    analyzed = nodes.analyze_product_query_node({**classified, "message": message})
    evidence = nodes.generate_product_response_node({
        **classified, **analyzed, "message": message, "products": [],
        "collect_evidence": True,
    })["reply_evidence"]
    assert evidence["kind"] == "product_reference"
    assert _ids(evidence["products"]) == ["7219"]


def test_classifier_outage_without_backend_route_asks_for_clarification(monkeypatch):
    from app.graph import dialogue_graph as graph
    from app.services.classifier import IntentClassificationResult

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="fallback", confidence=0.0, classification_status="service_unavailable",
        failure_reason="llm_service_unavailable",
    ))

    message = "ý tôi là cái kia"
    prepared = graph.preprocess_input_node({"session_id": "chat-degraded-unclear", "message": message})
    classified = graph.classify_intent_node({
        **prepared, "session_id": "chat-degraded-unclear", "message": message,
    })

    assert classified["need_clarification"] is True
    assert classified["clarification_prompt"] == "classifier_unavailable"
    assert graph.route_next_step(classified) == "clarification"
    evidence = graph.ask_clarification_node({**classified, "collect_evidence": True})["reply_evidence"]
    assert evidence == {"kind": "clarification", "reason": "classifier_unavailable", "options": []}
