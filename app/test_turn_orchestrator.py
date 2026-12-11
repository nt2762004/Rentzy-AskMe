"""Regression tests for one turn containing several grounded requests."""

import json
from io import BytesIO
from types import SimpleNamespace

from fastapi import UploadFile

from app.api.v1 import products as products_api
from app.api.v1 import chat as chat_api
from app.core.config import settings
from app.services import turn_orchestrator as turns
from app.services import reply_writer
from app.services.product_context import resolve_product_references
from app.services.session import SessionService
from app.services.customer_identity import _looks_like_contact_payload


def test_planner_rejects_invented_spans_and_keeps_all_requests(monkeypatch):
    message = "mẫu này giá bao nhiêu và size gì"
    monkeypatch.setattr(turns.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"tasks": [
            {"text": "mẫu này giá 1.000.000đ", "intent": "product"},
            {"text": "size gì", "intent": "product"},
        ]}),
    ))
    tasks, overflow = turns.plan_turn_tasks(message)
    assert [task.text for task in tasks] == ["mẫu này giá bao nhiêu", "size gì"]
    assert not overflow


def test_contact_value_does_not_swallow_a_product_question():
    assert _looks_like_contact_payload("0901234567")
    assert not _looks_like_contact_payload("0901234567, mẫu này giá bao nhiêu?")


def test_planner_accepts_only_ordered_source_spans_and_caps_work(monkeypatch):
    message = "giá mẫu 1? size mẫu 2? chính sách cọc? cách liên hệ? mẫu 3 còn không?"
    spans = ["giá mẫu 1", "size mẫu 2", "chính sách cọc", "cách liên hệ", "mẫu 3 còn không"]
    monkeypatch.setattr(turns.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"tasks": [{"text": span, "intent": "product"} for span in spans]}),
    ))
    tasks, overflow = turns.plan_turn_tasks(message)
    assert [task.text for task in tasks] == spans[:4]
    assert overflow


def test_comma_requests_split_but_search_constraints_stay_together(monkeypatch):
    monkeypatch.setattr(turns.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(TimeoutError()))
    tasks, _ = turns.plan_turn_tasks("giá mẫu 1, size mẫu 2")
    assert [task.text for task in tasks] == ["giá mẫu 1", "size mẫu 2"]
    tasks, _ = turns.plan_turn_tasks("tìm đầm đỏ, size M")
    assert [task.text for task in tasks] == ["tìm đầm đỏ, size M"]


def test_planner_cannot_collapse_two_clear_requests(monkeypatch):
    message = "mẫu này giá bao nhiêu và size gì"
    monkeypatch.setattr(turns.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"tasks": [{"text": message, "intent": "product"}]}),
    ))
    tasks, _ = turns.plan_turn_tasks(message)
    assert [task.text for task in tasks] == ["mẫu này giá bao nhiêu", "size gì"]


def test_turn_preserves_verified_parts_when_later_task_fails(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, mẫu này thuê 150.000đ; chính sách cọc mình chưa kiểm tra được ạ."}, ensure_ascii=False)
    ))
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda *_, **__: (
        [turns.TurnTask("giá mẫu 1"), turns.TurnTask("chính sách cọc")], False,
    ))
    seen = []

    def invoke(state):
        seen.append(state["message"])
        if len(seen) == 2:
            raise TimeoutError("backend unavailable")
        return {
            "reply_evidence": {"kind": "product_facts", "facts": [{
                "name": "Mẫu 1", "fields": ["price"], "price_current": 150000,
            }]},
            "referenced_products": [{"product_id": "1", "name": "Mẫu 1"}],
            "handled_by": "product_agent", "sub_intent": "product_price",
        }

    recorded = []
    result = turns.run_turn_tasks(
        "chat-multi", "giá mẫu 1 và chính sách cọc", invoke,
        record_asked=lambda *args, **kwargs: recorded.append((args, kwargs)),
    )
    assert seen == ["giá mẫu 1", "chính sách cọc"]
    assert "150.000đ" in result["reply_message"]
    assert "chưa kiểm tra" in result["reply_message"]
    assert recorded[0][1]["task_index"] == 0


def test_attached_image_search_is_not_repeated_but_its_question_is_answered(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, mẫu trong ảnh thuê 150.000đ ạ."}, ensure_ascii=False)
    ))
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda *_, **__: (
        [turns.TurnTask("tìm mẫu giống ảnh này size M", "product"),
         turns.TurnTask("mẫu đó giá bao nhiêu", "visual_search")], False,
    ))
    seen = []
    result = turns.run_turn_tasks(
        "chat-image-multi", "tìm mẫu giống ảnh này size M và mẫu đó giá bao nhiêu",
        lambda state: seen.append(state["message"]) or {
            "reply_evidence": {"kind": "product_facts", "facts": [{"fields": ["price"], "price_current": 150000}]},
            "handled_by": "product_agent",
        },
        visual_search_completed=True,
        initial_evidence={"kind": "visual_search", "status": "exact_match", "products": []},
        record_asked=lambda *_, **__: None,
    )
    assert seen == ["mẫu đó giá bao nhiêu"]
    assert "150.000đ" in result["reply_message"]


def test_turn_combines_cards_and_contact_action_in_order(monkeypatch):
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda *_, **__: (
        [turns.TurnTask("tìm đầm đỏ"), turns.TurnTask("liên hệ tư vấn")], False,
    ))
    calls = []

    def invoke(state):
        calls.append(state["message"])
        if len(calls) == 1:
            return {"reply_message": "Mình tìm được mẫu phù hợp.",
                    "products": [{"product_id": "A", "name": "Đầm A"}],
                    "sources": [{"title": "Catalog", "url": "https://rentzy.vn/a"}],
                    "handled_by": "product_agent"}
        return {"reply_message": "Nàng để lại thông tin liên hệ nhé.",
                "actions": [{"name": "offer_visual_contact"}],
                "sources": [{"title": "Support", "url": "https://rentzy.vn/support"}],
                "require_contact_info": True, "handled_by": "action_workflow"}

    result = turns.run_turn_tasks(
        "chat-cards-actions", "tìm đầm đỏ và liên hệ tư vấn", invoke,
        record_asked=lambda *_, **__: None,
    )
    assert calls == ["tìm đầm đỏ", "liên hệ tư vấn"]
    assert result["products"][0]["product_id"] == "A"
    assert result["actions"][0]["name"] == "offer_visual_contact"
    assert [source["title"] for source in result["sources"]] == ["Catalog", "Support"]
    assert result["require_contact_info"] is True


def test_reference_events_are_per_task_and_new_group_makes_short_reference_ambiguous(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    sid = "chat-reference-events"
    service.add_message(sid, role="user", content="giá mẫu 1 và size mẫu 2")
    service.add_product_context(sid, [
        {"product_id": "1", "name": "Mẫu Một"},
        {"product_id": "2", "name": "Mẫu Hai"},
    ], source="visual_search")
    service.record_asked_products(sid, [{"product_id": "1"}], sub_intent="product_price", task_index=0)
    service.record_asked_products(sid, [{"product_id": "2"}], sub_intent="product_size", task_index=1)
    session = service.get_session(sid)
    assert [event["task_index"] for event in session.product_request_events] == [0, 1]
    assert [event["products"][0]["product_id"] for event in session.product_request_events] == ["1", "2"]
    assert resolve_product_references(
        "mẫu đó", session.product_contexts,
        product_request_events=session.product_request_events,
    ).referenced_products[0]["product_id"] == "2"
    service.add_message(sid, role="user", content="Tìm ảnh khác")
    service.add_product_context(sid, [
        {"product_id": "3", "name": "Mẫu Ba"},
        {"product_id": "4", "name": "Mẫu Bốn"},
    ], source="visual_search")
    session = service.get_session(sid)
    resolution = resolve_product_references(
        "mẫu đó", session.product_contexts,
        product_request_events=session.product_request_events,
    )
    assert not resolution.referenced_products
    assert len(resolution.ambiguous_products) == 2


def test_new_result_group_in_same_user_turn_invalidates_previous_short_reference(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    sid = "chat-same-turn-group"
    service.add_message(sid, role="user", content="mẫu A giá bao nhiêu và tìm mẫu khác")
    service.add_product_context(sid, [{"product_id": "A", "name": "Mẫu A"}], source="visual_search")
    service.record_asked_products(sid, [{"product_id": "A"}], task_index=0)
    service.add_product_context(sid, [
        {"product_id": "B", "name": "Mẫu B"},
        {"product_id": "C", "name": "Mẫu C"},
    ], source="text_product_search")
    current = service.get_session(sid)
    resolution = resolve_product_references(
        "mẫu đó", current.product_contexts,
        product_request_events=current.product_request_events,
    )
    assert not resolution.referenced_products
    assert {item["product_id"] for item in resolution.ambiguous_products} == {"B", "C"}


def test_session_upgrade_keeps_product_events_in_conversation_order(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    for sid, product_id in (("guest-upgrade", "1"), ("known-upgrade", "2")):
        service.add_message(sid, role="user", content=f"giá mẫu {product_id}")
        service.add_product_context(sid, [{"product_id": product_id, "name": f"Mẫu {product_id}"}], source="visual_search")
        service.record_asked_products(sid, [{"product_id": product_id}], sub_intent="product_price")
    merged = service.migrate_session("guest-upgrade", "known-upgrade")
    assert [group["turn_index"] for group in merged.product_contexts] == [1, 2]
    assert [group["user_turn"] for group in merged.product_contexts] == [1, 2]
    assert [event["user_turn"] for event in merged.product_request_events] == [1, 2]
    assert [event["context_count"] for event in merged.product_request_events] == [1, 2]


def test_visual_message_answers_after_card_is_saved(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, Chân váy golf có size M ạ."}, ensure_ascii=False)
    ))
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(products_api, "session_service", service)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "reply_message": "Mình đã tìm thấy mẫu trong ảnh.",
        "visual_result_type": "exact_match",
        "products": [{
            "product_id": "AZURE1", "name": "Chân váy golf",
            "category": "skirt", "similarity_score": 1.0,
            "rental_price": 150000, "available_sizes": ["M"],
            "primary_image_url": "https://rentzy.vn/azure1.jpg",
        }],
    })

    def invoke(state):
        session = service.get_session(state["session_id"])
        assert len(session.product_contexts) == 1
        assert len(session.messages) == 1
        return {
            "reply_evidence": {"kind": "product_facts", "facts": [{
                "name": "Chân váy golf", "fields": ["size"], "sizes_current": ["M"],
            }]},
            "referenced_products": session.product_contexts[0]["products"],
            "sub_intent": "product_size", "handled_by": "product_agent",
        }

    monkeypatch.setattr(products_api.dialogue_graph, "invoke", invoke)
    result = products_api.visual_product_search(
        x_rentzy_session_token="token",
        image=UploadFile(file=BytesIO(b"image"), filename="sample.png"),
        session_id="chat-visual-question", message="mẫu này còn size gì", limit=4,
    )
    session = service.get_session("chat-visual-question")
    assert result.products[0].product_id == "AZURE1"
    assert "size M" in result.reply_message
    assert len(session.product_contexts) == 1
    assert [item.role for item in session.messages] == ["user", "assistant"]
    assert session.product_request_events[0]["products"][0]["product_id"] == "AZURE1"


def test_visual_message_size_question_uses_real_dialogue_graph(monkeypatch):
    from app.agents.product import nodes
    from app.graph import dialogue_graph as graph_module

    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(products_api, "session_service", service)
    monkeypatch.setattr(graph_module, "session_service", service)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    card = {"product_id": "1234", "name": "AZURE1 - Chân váy golf", "category": "skirt",
            "similarity_score": 1.0, "rental_price": 150000, "available_sizes": ["M"]}
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "reply_message": "Mình đã tìm thấy mẫu trong ảnh.",
        "visual_result_type": "exact_match", "products": [card],
    })
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: card)
    final_calls = []
    def generate_final(**kwargs):
        final_calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ, mẫu này có size M ạ."}, ensure_ascii=False))
    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_final)
    result = products_api.visual_product_search(
        x_rentzy_session_token="token",
        image=UploadFile(file=BytesIO(b"image"), filename="sample.png"),
        session_id="chat-real-visual-question", message="mẫu này còn size gì", limit=4,
    )
    session = service.get_session("chat-real-visual-question")
    assert "size M" in result.reply_message
    assert len(final_calls) == 1
    assert len(session.product_contexts) == 1
    assert session.product_request_events[0]["sub_intent"] == "product_size"


def test_image_without_text_still_uses_one_final_writer(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(products_api, "session_service", service)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "visual_result_type": "similar_match",
        "products": [{"product_id": "1234", "name": "Đầm A", "category": "dress",
                      "similarity_score": 0.9, "rental_price": 150000,
                      "description": "Bảng số đo: S (80-84/60-64)", "available_sizes": ["S", "M"]},
                     {"product_id": "5678", "name": "Đầm B", "category": "dress",
                      "similarity_score": 0.8, "rental_price": 200000}],
        "reply_evidence": {"kind": "visual_search", "status": "similar_match",
                           "products": [{"product_id": "1234", "name": "Đầm A", "rental_price": 150000},
                                        {"product_id": "5678", "name": "Đầm B", "rental_price": 200000}]},
    })
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ, mình tìm được Đầm A tương tự ảnh Nàng gửi ạ."}, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", generate_content)
    result = products_api.visual_product_search(
        x_rentzy_session_token="token",
        image=UploadFile(file=BytesIO(b"image"), filename="sample.png"),
        session_id="chat-image-only-writer", message=None, limit=1,
    )
    assert "Đầm A" in result.reply_message
    assert len(calls) == 1
    assert "Đầm B" not in calls[0]["contents"]
    assert "Bảng số đo" not in calls[0]["contents"]
    assert "available_sizes" not in calls[0]["contents"]
    assert "rental_price" not in calls[0]["contents"]
    assert len(result.products) == 1
    assert result.products[0].description == "Bảng số đo: S (80-84/60-64)"
    assert service.get_session("chat-image-only-writer").product_contexts[0]["products"][0]["description"] == "Bảng số đo: S (80-84/60-64)"
    assert len(service.get_session("chat-image-only-writer").product_contexts) == 1


def test_visual_request_combines_price_and_policy_without_duplicate_search(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Mẫu A thuê 150.000đ. Chính sách cọc mình chưa kiểm tra được ạ."}, ensure_ascii=False)
    ))
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(products_api, "session_service", service)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "reply_message": "Mình đã tìm thấy mẫu trong ảnh.",
        "visual_result_type": "exact_match",
        "products": [{"product_id": "1234", "name": "Mẫu A", "category": "dress",
                      "similarity_score": 1.0, "rental_price": 150000}],
    })
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda *_, **__: (
        [turns.TurnTask("giá mẫu này"), turns.TurnTask("chính sách cọc")], False,
    ))
    called = []

    def invoke(state):
        called.append(state["message"])
        assert len(service.get_session(state["session_id"]).product_contexts) == 1
        return {"reply_evidence": {"kind": "product_facts", "facts": [{
                    "name": "Mẫu A", "fields": ["price"], "price_current": 150000,
                }]} if len(called) == 1 else {"kind": "knowledge", "status": "no_evidence"},
                "handled_by": "product_agent" if len(called) == 1 else "overview_agent",
                "referenced_products": service.get_session(state["session_id"]).product_contexts[0]["products"]
                if len(called) == 1 else [],
                "sub_intent": "product_price" if len(called) == 1 else "deposit_policy"}

    monkeypatch.setattr(products_api.dialogue_graph, "invoke", invoke)
    response = products_api.visual_product_search(
        x_rentzy_session_token="token",
        image=UploadFile(file=BytesIO(b"image"), filename="sample.png"),
        session_id="chat-visual-multi", message="giá mẫu này và chính sách cọc", limit=4,
    )
    assert called == ["giá mẫu này", "chính sách cọc"]
    assert response.reply_message.lower().index("150.000đ") < response.reply_message.lower().index("chính sách cọc")
    session = service.get_session("chat-visual-multi")
    assert len(session.product_contexts) == 1
    assert [item.role for item in session.messages] == ["user", "assistant"]


def test_visual_request_keeps_extra_text_search_card(monkeypatch):
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    service = SessionService()
    monkeypatch.setattr(products_api, "session_service", service)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "reply_message": "Mẫu trong ảnh đã được tìm thấy.",
        "visual_result_type": "exact_match",
        "products": [{"product_id": "1", "name": "Mẫu ảnh", "category": "dress",
                      "similarity_score": 1.0, "rental_price": 150000}],
    })
    monkeypatch.setattr(products_api.dialogue_graph, "invoke", lambda _: {
        "reply_message": "Mình tìm được thêm mẫu này.", "handled_by": "product_agent",
        "products": [{"product_id": "2", "name": "Mẫu tìm thêm", "category": "dress",
                      "rental_price": 200000}],
    })
    response = products_api.visual_product_search(
        x_rentzy_session_token="token",
        image=UploadFile(file=BytesIO(b"image"), filename="sample.png"),
        session_id="chat-visual-more", message="tìm thêm đầm đỏ", limit=4,
    )
    assert [item.product_id for item in response.products] == ["1"]
    assert [item.product_id for item in response.recommendation_products] == ["2"]


def test_text_chat_returns_one_ordered_reply_for_two_requests(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({"reply_message": "Dạ, mẫu này thuê 150.000đ và có size M ạ."}, ensure_ascii=False)
    ))
    monkeypatch.setattr(settings, "SESSION_AUTH_ENFORCED", False)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda *_, **__: (
        [turns.TurnTask("giá mẫu này", "product"), turns.TurnTask("size mẫu này", "product")], False,
    ))
    seen = []

    def invoke(state):
        seen.append(state["message"])
        return {
            "intent": "product", "handled_by": "product_agent",
            "sub_intent": "product_price" if len(seen) == 1 else "product_size",
            "reply_evidence": {"kind": "product_facts", "facts": [{
                "fields": ["price"] if len(seen) == 1 else ["size"],
                "price_current": 150000 if len(seen) == 1 else None,
                "sizes_current": ["M"] if len(seen) != 1 else [],
            }]},
            "referenced_products": [],
        }

    monkeypatch.setattr(chat_api.dialogue_graph, "invoke", invoke)
    sid = "chat-two-requests"
    response = chat_api.chat_with_askme(
        chat_api.ChatRequest(session_id=sid, message="giá mẫu này và size mẫu này"), None,
    )
    assert seen == ["giá mẫu này", "size mẫu này"]
    assert response.reply_message.index("150.000đ") < response.reply_message.index("size M")
    messages = chat_api.session_service.get_session(sid).messages
    assert [item.role for item in messages] == ["user", "assistant"]


def test_chat_burst_messages_persist_user_turns_and_assistant_segments(monkeypatch):
    monkeypatch.setattr(reply_writer.llm_service, "generate_content", lambda **_: SimpleNamespace(
        text=json.dumps({
            "reply_segments": [
                {"text": "Mẫu đầm có giá thuê 150.000đ ạ.", "topic": "product"},
                {"text": "Chính sách cọc cần cọc trước 50% khi đặt lịch nhé.", "topic": "overview"},
            ],
            "reply_message": "Mẫu đầm có giá thuê 150.000đ ạ.\n\nChính sách cọc cần cọc trước 50% khi đặt lịch nhé.",
        }, ensure_ascii=False)
    ))
    monkeypatch.setattr(settings, "SESSION_AUTH_ENFORCED", False)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda *_, **__: (
        [turns.TurnTask("giá mẫu này", "product"), turns.TurnTask("tiền cọc sao", "overview")], False,
    ))

    def invoke(state):
        if "giá" in state["message"]:
            return {
                "intent": "product", "handled_by": "product_agent",
                "reply_evidence": {"kind": "product_facts", "facts": [{"price_current": 150000}]},
                "products": [{"product_id": "10", "name": "Đầm A", "rental_price": 150000, "available_sizes": ["M"]}],
                "referenced_products": [],
            }
        return {
            "intent": "overview", "handled_by": "overview_agent",
            "reply_evidence": {"kind": "overview", "text": "Cọc 50%"},
            "sources": [{"document_title": "Chính sách cọc", "asset_urls": ["/api/v1/knowledge/assets/a1"]}],
            "referenced_products": [],
        }

    monkeypatch.setattr(chat_api.dialogue_graph, "invoke", invoke)
    sid = "chat-burst-persist"
    response = chat_api.chat_with_askme(
        chat_api.ChatRequest(
            session_id=sid,
            burst_messages=["giá mẫu này", "tiền cọc sao"],
        ),
        None,
    )

    assert len(response.reply_segments) == 2
    assert response.reply_segment_attachments == [["products"], ["knowledge_assets"]]
    messages = chat_api.session_service.get_session(sid).messages
    assert [(m.role, m.content) for m in messages[:2]] == [
        ("user", "giá mẫu này"),
        ("user", "tiền cọc sao"),
    ]
    assert messages[2].role == "assistant"
    assert messages[2].segments == response.reply_segments


def test_membership_session_sends_reference_image_once_then_replays_only_on_request(monkeypatch):
    seen_evidence = []

    def fake_writer(**kwargs):
        prompt_payload = json.loads(kwargs["contents"])
        seen_evidence.append(prompt_payload["evidence"])
        return SimpleNamespace(text=json.dumps({
            "reply_segments": [{"text": "Dạ Rentzy gửi bạn thông tin gói ưu đãi ạ.", "topic": "overview"}],
            "reply_message": "Dạ Rentzy gửi bạn thông tin gói ưu đãi ạ.",
        }, ensure_ascii=False))

    monkeypatch.setattr(reply_writer.llm_service, "generate_content", fake_writer)
    monkeypatch.setattr(settings, "SESSION_AUTH_ENFORCED", False)
    monkeypatch.setattr(chat_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(turns, "plan_turn_tasks", lambda msg, **__: ([turns.TurnTask(msg, "overview")], False))

    asset_url = "/api/v1/knowledge/assets/pkg-1"
    membership_source = {
        "chunk_id": "chk-pkg-1",
        "document_id": "doc-pkg-1",
        "document_title": "GÓI THUÊ ƯU ĐÃI",
        "topic": "Gói thành viên",
        "asset_urls": [asset_url],
    }

    def invoke(state):
        return {
            "intent": "overview",
            "sub_intent": "membership_info",
            "handled_by": "overview_agent",
            "reply_evidence": {
                "kind": "overview",
                "sub_intent": "membership_info",
                "status": "found",
                "knowledge_chunks": ["Gói 3.900.000 và 4.900.000"],
                "sources": [dict(membership_source)],
            },
            "sources": [dict(membership_source)],
            "referenced_products": [],
        }

    monkeypatch.setattr(chat_api.dialogue_graph, "invoke", invoke)
    sid = "chat-membership-once"

    # Turn 1: sends the reference image once and persists shown_knowledge_assets
    res1 = chat_api.chat_with_askme(
        chat_api.ChatRequest(session_id=sid, message="Các gói Membership thành viên gồm những gì?"), None,
    )
    assert res1.sources[0]["asset_urls"] == [asset_url]
    assert res1.reply_segment_attachments == [["knowledge_assets"]]
    assert [e["asset_url"] for e in chat_api.session_service.get_session(sid).shown_knowledge_assets] == [asset_url]

    # Turn 2: follow-up on the same topic suppresses duplicate image and adds knowledge_media_note
    res2 = chat_api.chat_with_askme(
        chat_api.ChatRequest(session_id=sid, message="Đơn đầu tiên của gói 4.900.000 áp dụng thế nào?"), None,
    )
    assert res2.sources[0]["asset_urls"] == []
    assert res2.reply_segment_attachments == [[]]
    assert "knowledge_media_note" in seen_evidence[1][0]

    # Turn 3: user explicitly asks to view the image again -> replays asset_url
    res3 = chat_api.chat_with_askme(
        chat_api.ChatRequest(session_id=sid, message="Cho mình xem lại ảnh gói thành viên lúc nãy"), None,
    )
    assert res3.sources[0]["asset_urls"] == [asset_url]
    assert res3.reply_segment_attachments == [["knowledge_assets"]]
