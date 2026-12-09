"""Regression tests for catalog-backed product sizes."""

from tests.redis_fake import RedisFake

import httpx
import json
from types import SimpleNamespace

from app.agents.product import nodes
from app.graph import dialogue_graph as graph
from app.services import rentzy_catalog, reply_writer
from app.services.classifier import IntentClassificationResult, SUB_INTENTS
from app.services.product_context import (
    catalog_overview_sub_intent,
    catalog_price_sub_intent,
    catalog_rental_duration_sub_intent,
    catalog_size_sub_intent,
)
from app.services.session import SessionService


def _detail(product_id="5313", sizes=None, price=150000):
    return {
        "product_id": int(product_id),
        "name": "AZURE1",
        "rental_price": price,
        "available_sizes": ["M"] if sizes is None else sizes,
        "detail_url": f"https://rentzy.vn/product/{product_id}",
    }


def _model_reply(message):
    return SimpleNamespace(text=json.dumps({"reply_message": message}, ensure_ascii=False))


def test_catalog_detail_reads_actual_attribute_serial_size(monkeypatch):
    raw = {
        "id": 5313,
        "name": "AZURE1",
        "attributeSerials": [{"size": "M", "serials": ["AZURE1-M-1"]}],
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=raw))
    with httpx.Client(transport=transport) as client:
        result = rentzy_catalog.rentzy_catalog_service.get_product_by_id(5313, client=client)
    assert result["available_sizes"] == ["M"]
    assert rentzy_catalog.normalize_available_sizes("Freesize") == ["FREESIZE"]


def test_catalog_detail_size_fallback_never_overrides_attribute_serials():
    raw = {
        "id": 5313, "name": "AZURE1",
        "attributeSerials": [{"size": "M", "serials": ["AZURE1-M-1"]}],
        "availableSizes": ["S"],
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=raw))
    with httpx.Client(transport=transport) as client:
        result = rentzy_catalog.rentzy_catalog_service.get_product_by_id(5313, client=client)
    assert result["available_sizes"] == ["M"]


def test_visual_card_sizes_are_hydrated_from_correct_catalog_ids(monkeypatch):
    monkeypatch.setattr(
        nodes.rentzy_catalog_service, "get_product_by_id",
        lambda product_id: _detail(product_id, ["M"] if product_id == 5313 else ["S"]),
    )
    monkeypatch.setattr(nodes.product_vision_analyzer, "analyze_image", lambda **_: {
        "reply_message": "Catalog result",
        "visual_result_type": "exact_match",
        "rentzy_products": [
            {"product_id": "5313", "name": "AZURE1", "available_sizes": []},
            {"product_id": "10879", "name": "LAVIE20", "available_sizes": []},
        ],
    })
    result = nodes.generate_product_response_node({"image_bytes": b"image", "message": "", "collect_evidence": True})
    assert [card["available_sizes"] for card in result["products"]] == [["M"], ["S"]]


def test_visual_card_does_not_invent_freesize_when_detail_unavailable(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    monkeypatch.setattr(nodes.product_vision_analyzer, "analyze_image", lambda **_: {
        "reply_message": "Catalog result",
        "visual_result_type": "exact_match",
        "rentzy_product": {"product_id": "5313", "name": "AZURE1", "available_sizes": ["Freesize"]},
    })
    result = nodes.generate_product_response_node({"image_bytes": b"image", "message": "", "collect_evidence": True})
    assert result["products"][0]["available_sizes"] == []


def test_reference_cards_receive_their_own_sizes(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda product_id: _detail(
        product_id, ["M"] if product_id == 5313 else ["L"],
    ))
    recognized = []
    recommendations = [{"product_id": "5313"}, {"product_id": "10879"}]
    nodes._hydrate_display_sizes(recognized, recommendations)
    assert [item["available_sizes"] for item in recommendations] == [["M"], ["L"]]


def test_legacy_visual_cards_hydrate_independent_availability(monkeypatch):
    monkeypatch.setattr(
        nodes.rentzy_catalog_service, "get_product_by_id",
        lambda product_id: {
            5313: {**_detail(5313, ["M"]), "is_coming": False, "availability_status": "available"},
            10879: {**_detail(10879, ["S"]), "is_coming": True, "availability_status": "coming_soon"},
        }.get(product_id),
    )
    monkeypatch.setattr(nodes.product_vision_analyzer, "analyze_image", lambda **_: {
        "reply_message": "",
        "visual_result_type": "similar_match",
        "rentzy_products": [
            {"product_id": "5313", "name": "AZURE1"},
            {"product_id": "10879", "name": "LAVIE20"},
            {"product_id": "99999", "name": "UNKNOWN"},
        ],
    })
    result = nodes.generate_product_response_node({"image_bytes": b"image", "message": "", "collect_evidence": True})
    assert [(c["product_id"], c["is_coming"], c["availability_status"]) for c in result["products"]] == [
        ("5313", False, "available"),
        ("10879", True, "coming_soon"),
        ("99999", None, None),
    ]


def test_size_and_price_followup_use_authoritative_detail(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: _detail())
    replies = iter((
        "Dạ, AZURE1 có size M ạ.",
        "Dạ, AZURE1 không có size S ạ; mẫu này có size M.",
        "Dạ, AZURE1 thuê 150.000đ và có size M ạ.",
    ))
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(next(replies)))
    product = {"product_id": "5313", "name": "AZURE1", "rental_price": 150000}
    state = {"message": "mẫu này có size gì", "sub_intent": "product_size", "referenced_products": [product]}
    assert nodes.retrieve_product_knowledge_node(state)["retrieved_chunks"] == []
    assert "size M" in nodes.generate_product_response_node(state)["reply_message"]
    state.update(message="có size S không", sub_intent="product_size")
    assert "không có size S" in nodes.generate_product_response_node(state)["reply_message"]
    state.update(message="mẫu này giá và size gì", sub_intent="product_price_size")
    reply = nodes.generate_product_response_node(state)["reply_message"]
    assert "size M" in reply and "150.000đ" in reply


def test_product_fact_outage_does_not_make_up_an_answer(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: _detail(sizes=["M"]))
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(TimeoutError()))
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["M"], "rental_price": 150000}
    state = {"referenced_products": [product], "chat_history": []}
    questions = [
        ("mẫu này giá thuê nhiêu vậy", "product_price"),
        ("còn size nào", "product_size"),
        ("có mỗi size M hả", "product_size"),
        ("còn size nào khác không", "product_size"),
    ]
    replies = []
    for question, intent in questions:
        state["message"] = question
        state["sub_intent"] = intent
        state["chat_history"].append({"role": "user", "content": question})
        reply = nodes.generate_product_response_node(state)["reply_message"]
        replies.append(reply)
        state["chat_history"].append({"role": "assistant", "content": reply})
    assert replies == [reply_writer.SAFE_REPLY_FALLBACK] * len(questions)
    assert nodes.generate_product_response_node(state)["reply_error"] == "reply_generation_failed"


def test_other_size_llm_receives_immediately_previous_user_size(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: _detail(sizes=["M", "S", "L"]))
    observed = []
    def answer(**kwargs):
        facts = json.loads(kwargs["contents"])["evidence"][0]["facts"]
        observed.append(facts[0].get("compared_size"))
        if facts[0].get("compared_size") == "M":
            return _model_reply("Dạ, ngoài size M, AZURE1 có thêm size S và L ạ.")
        return _model_reply("Dạ, AZURE1 có các size M, S và L ạ.")
    monkeypatch.setattr(nodes.llm_service, "generate_content", answer)
    state = {
        "message": "còn size nào khác không", "sub_intent": "product_size",
        "referenced_products": [{"product_id": "5313", "name": "AZURE1", "available_sizes": ["M", "S", "L"]}],
        "chat_history": [
            {"role": "user", "content": "có mỗi size M hả"},
            {"role": "assistant", "content": "Theo catalog có nhiều size."},
            {"role": "user", "content": "còn size nào khác không"},
        ],
    }
    reply = nodes.generate_product_response_node(state)["reply_message"]
    assert "ngoài size M" in reply
    assert observed[-1] == "M"
    state["chat_history"][-3]["content"] = "mẫu này đẹp không"
    reply_without_anchor = nodes.generate_product_response_node(state)["reply_message"]
    assert "size M, S và L" in reply_without_anchor
    assert "ngoài size" not in reply_without_anchor
    assert observed[-1] is None
    state["message"] = "mẫu thứ 2 còn size nào khác không"
    state["chat_history"][-1]["content"] = state["message"]
    state["chat_history"][-3]["content"] = "mẫu đầu có mỗi size M hả"
    reply_new_product = nodes.generate_product_response_node(state)["reply_message"]
    assert "size M, S và L" in reply_new_product
    assert "ngoài size" not in reply_new_product
    assert observed[-1] is None


def test_size_followup_handles_unknown_and_multiple_products(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    product = {"product_id": "5313", "name": "AZURE1", "product_detail_url": "https://rentzy.vn/product/5313"}
    state = {"message": "có size gì", "sub_intent": "product_size", "referenced_products": [product]}
    result = nodes.generate_product_response_node({**state, "collect_evidence": True})
    assert result["reply_evidence"]["status"] == "found"
    state["referenced_products"] = []
    assert nodes.generate_product_response_node({**state, "collect_evidence": True})["reply_evidence"]["status"] == "unresolved_product"


def test_classifier_size_vocabulary_and_latest_reference_resolution(monkeypatch):
    assert {"product_overview", "product_size", "product_price_size"} <= SUB_INTENTS["product"]
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context("chat-size", [{"product_id": "5313", "name": "AZURE1"}], source="visual_search")
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: IntentClassificationResult(
        intent="product", sub_intent="product_size", confidence=0.99,
        need_clarification=False, classification_status="success",
    ))
    result = graph.classify_intent_node({"session_id": "chat-size", "message": "có size gì", "chat_history": []})
    assert result["referenced_products"][0]["product_id"] == "5313"
    assert graph.route_next_step(result) == "product_agent"
    assert nodes.analyze_product_query_node({**result, "message": "có size gì"})["sub_intent"] == "product_size"
    service.add_product_context("chat-size", [{"product_id": "9"}, {"product_id": "10"}], source="visual_search")
    result = graph.classify_intent_node({"session_id": "chat-size", "message": "có size gì", "chat_history": []})
    assert not result["referenced_products"]
    assert len(result["ambiguous_products"]) == 2


def test_catalog_fact_guard_blocks_llm_hallucination_on_size_question(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context(
        "chat-size-guard", [{"product_id": "5313", "name": "AZURE1"}], source="visual_search",
    )
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: (_ for _ in ()).throw(
        AssertionError("explicit product size questions must not depend on LLM classification")
    ))
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: _detail())
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply("Dạ, size S đến L, được hoàn tiền ạ."))
    state = {"session_id": "chat-size-guard", "message": "có size gì", "chat_history": []}
    classified = graph.classify_intent_node(state)
    assert classified["sub_intent"] == "product_size"
    assert graph.route_next_step(classified) == "product_agent"
    analyzed = nodes.analyze_product_query_node({**classified, "message": state["message"]})
    evidence = nodes.generate_product_response_node({**classified, **analyzed, "message": state["message"], "collect_evidence": True})["reply_evidence"]
    assert evidence["facts"][0]["sizes_current"] == ["M"]


def test_catalog_overview_guard_returns_only_verified_catalog_facts(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.add_product_context(
        "chat-overview-guard",
        [{"product_id": "5313", "name": "AZURE1"}],
        source="visual_search",
    )
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: (_ for _ in ()).throw(
        AssertionError("explicit product overview questions must not depend on LLM classification")
    ))
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        **_detail(),
        "brand_name": "Azureway Golf",
        "category": "Chân váy golf",
        "description": "<p>Chân váy golf co giãn.</p>",
    })

    state = {
        "session_id": "chat-overview-guard",
        "message": "mẫu này có thông tin như nào",
        "chat_history": [],
    }
    classified = graph.classify_intent_node(state)
    assert classified["sub_intent"] == "product_overview"
    assert graph.route_next_step(classified) == "product_agent"

    analyzed = nodes.analyze_product_query_node({**classified, "message": state["message"]})
    evidence = nodes.generate_product_response_node({
        **classified,
        **analyzed,
        "message": state["message"],
        "collect_evidence": True,
    })["reply_evidence"]

    fact = evidence["facts"][0]
    assert fact["fields"] == [
        "name", "brand", "category", "description", "price", "size", "detail_url",
    ]
    assert fact["name"] == "AZURE1"
    assert fact["brand"] == "Azureway Golf"
    assert fact["category"] == "Chân váy golf"
    assert fact["description"] == "Chân váy golf co giãn."
    assert fact["price_current"] == 150000
    assert fact["sizes_current"] == ["M"]
    assert fact["detail_url"] == "https://rentzy.vn/product/5313"


def test_catalog_fact_guard_asks_for_product_when_session_context_is_missing(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    monkeypatch.setattr(graph, "session_service", SessionService())
    monkeypatch.setattr(graph.intent_classifier, "classify", lambda *_, **__: (_ for _ in ()).throw(
        AssertionError("size question must remain grounded even without session context")
    ))
    result = graph.classify_intent_node({"session_id": "chat-no-product", "message": "có size gì", "chat_history": []})
    assert result["sub_intent"] == "product_size"
    evidence = nodes.generate_product_response_node({**result, "message": "có size gì", "collect_evidence": True})["reply_evidence"]
    assert evidence["status"] == "unresolved_product"


def test_catalog_fact_guard_is_not_general_size_search_classifier():
    assert catalog_overview_sub_intent("mẫu này có thông tin như nào") == "product_overview"
    assert catalog_overview_sub_intent("giới thiệu chi tiết sản phẩm này") == "product_overview"
    assert catalog_overview_sub_intent("tìm mẫu có thông tin size M") is None
    assert catalog_size_sub_intent("có size gì") == "product_size"
    assert catalog_size_sub_intent("mẫu này giá và size gì") == "product_price_size"
    assert catalog_size_sub_intent("tìm đầm size M") is None
    assert catalog_size_sub_intent("tôi mặc size M") is None
    assert catalog_price_sub_intent("mẫu 3 giá bao nhiêu") == "product_price"
    assert catalog_price_sub_intent("giá thuê 2 mẫu") == "product_price"
    assert catalog_price_sub_intent("tìm váy giá dưới 1 triệu") is None


def test_rental_duration_followup_is_not_a_price_question(monkeypatch):
    assert catalog_rental_duration_sub_intent("giá thuê đó là trong bao nhiêu ngày vậy") == "product_rental_duration"
    assert catalog_price_sub_intent("giá thuê đó là trong bao nhiêu ngày vậy") is None
    assert catalog_rental_duration_sub_intent("thời gian thuê chung là bao lâu") is None
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    session_id = "chat-duration-followup"
    service.add_product_context(session_id, [{
        "product_id": "5313", "name": "DAISY17 - Đầm ngắn cúp ngực Solei đen",
        "rental_price": 420000,
    }], source="visual_search")
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": 5313, "name": "DAISY17 - Đầm ngắn cúp ngực Solei đen",
        "rental_price": 420000,
    })
    service.add_message(session_id, role="user", content="giá thuê đó là trong bao nhiêu ngày vậy")
    output = graph.dialogue_graph.invoke({
        "session_id": session_id,
        "message": "giá thuê đó là trong bao nhiêu ngày vậy",
        "collect_evidence": True,
    })
    assert output["sub_intent"] == "product_rental_duration"
    assert output["reply_evidence"]["facts"][0]["fields"] == ["rental_duration"]
    assert output["reply_evidence"]["facts"][0]["duration_status"] == "not_provided_by_catalog_or_card"


def test_inbound_log_records_metadata_without_question_preview(monkeypatch, caplog):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(graph, "session_service", service)
    service.set_user_profile("chat-preview", {"name": "Nguyễn Văn A", "phone": "0901234567"})
    with caplog.at_level("INFO", logger=graph.logger.name):
        graph.preprocess_input_node({
            "session_id": "chat-preview",
            "message": "Tôi là Nguyễn Văn A, số 0901234567; giá thuê bao nhiêu?",
        })
    event = next(record for record in caplog.records if record.getMessage() == "input_prepared")
    assert event.stage == "preprocess"
    assert event.message_chars == 55
    assert event.greeting is False
    assert "giá thuê bao nhiêu" not in caplog.text
    assert "0901234567" not in caplog.text
    assert "Nguyễn Văn A" not in caplog.text


def test_displayed_size_survives_session_reload(monkeypatch):
    HashStore = RedisFake

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    store = HashStore()
    writer = SessionService()
    writer._redis_client = store
    writer.add_product_context(
        "chat-size-reload",
        [{"product_id": "5313", "name": "AZURE1", "available_sizes": ["M"]}],
        source="visual_search",
    )
    reader = SessionService()
    reader._redis_client = store
    assert reader.get_session("chat-size-reload").product_contexts[0]["products"][0]["available_sizes"] == ["M"]


def test_current_and_displayed_price_size_are_both_reported(monkeypatch):
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, giá hiện tại của MONT25 là 1.250.000đ, thẻ đã hiển thị lúc 23/11/2026 20:14 là 3.000.000đ. "
        "Size hiện tại là M, còn thẻ đã hiển thị size S+ ạ."
    ))
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: _detail(
        "9049", ["M"], 1250000,
    ))
    reply = nodes.generate_product_response_node({
        "message": "mẫu đầu giá thuê và size như nào", "sub_intent": "product_price_size",
        "referenced_products": [{
            "product_id": "9049", "name": "MONT25", "rental_price": 3000000,
            "available_sizes": ["S+"], "displayed_at": "2026-11-23T20:14:00",
        }],
    })["reply_message"]
    assert "1.250.000đ" in reply and "3.000.000đ" in reply
    assert "size hiện tại là m" in reply.lower() and "size s+" in reply.lower()
    assert "23/11/2026 20:14" in reply
    assert "hiện có sẵn tại kho" not in reply and "chính sách" not in reply.lower()


def test_unavailable_catalog_labels_displayed_snapshot(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, thẻ đã hiển thị giá 3.000.000đ và size S+ cho MONT25; mình chưa xác minh được giá và size hiện tại ạ."
    ))
    reply = nodes.generate_product_response_node({
        "message": "giá và size", "sub_intent": "product_price_size",
        "referenced_products": [{
            "product_id": "9049", "name": "MONT25", "rental_price": 3000000,
            "available_sizes": ["S+"],
        }],
    })["reply_message"]
    assert "3.000.000đ" in reply and "S+" in reply
    assert "chưa xác minh" in reply
