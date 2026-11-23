"""Natural product wording must stay inside backend-verified facts."""

import json
from types import SimpleNamespace

import pytest

from app.agents.product import nodes
from app.services.product_fact_response import (
    build_product_facts,
    validate_product_fact_reply,
)


def _model_reply(text):
    return SimpleNamespace(text=json.dumps({"reply_message": text}, ensure_ascii=False))


def _state(message="có mỗi size S à", sub_intent="product_size", products=None):
    return {
        "message": message,
        "sub_intent": sub_intent,
        "referenced_products": products or [{
            "product_id": "5313", "name": "AZURE1", "available_sizes": ["S"],
            "rental_price": 150000, "displayed_at": "2026-11-23T20:14:00",
        }],
    }


def test_llm_writes_natural_single_size_confirmation(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    prompts = []
    def generate_content(**kwargs):
        prompts.append(kwargs["contents"])
        return _model_reply("Dạ đúng rồi, theo catalog hiện tại mẫu này chỉ được liệt kê size S thôi ạ.")
    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert reply == "Dạ đúng rồi, theo catalog hiện tại mẫu này chỉ được liệt kê size S thôi ạ."
    assert len(prompts) == 1
    assert "AZURE1" in prompts[0]
    assert "product_contexts" not in prompts[0]


def test_backend_fallback_corrects_single_size_question(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S", "M"], "rental_price": 150000,
    })
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ đúng rồi, theo catalog hiện tại mẫu này chỉ được liệt kê size S thôi ạ."
    ))
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert reply.startswith("Dạ không ạ")
    assert "S, M" in reply


def test_llm_writes_verified_price_and_size_together(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    natural = "Dạ, giá thuê hiện tại của AZURE1 là 150.000đ và theo catalog mẫu này được liệt kê size S ạ."
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(natural))
    reply = nodes.generate_product_response_node(_state(
        "mẫu này giá và size gì", "product_price_size",
    ))["reply_message"]
    assert reply == natural


@pytest.mark.parametrize("bad_reply", [
    "Dạ, giá thuê hiện tại của AZURE1 là 250.000đ, size được liệt kê là S ạ.",
    "Dạ, giá thuê hiện tại của AZURE1 là 150.000đ, size được liệt kê là M ạ.",
    "Dạ, giá thuê hiện tại của DATT63 là 150.000đ, size được liệt kê là S ạ.",
    "Dạ, giá thuê hiện tại của AZURE1 là 150.000đ, size được liệt kê là S, còn hàng ạ.",
    "Dạ, giá thuê hiện tại của AZURE1 là 150.000đ, size được liệt kê là S, có voucher ạ.",
    "Dạ, giá thuê hiện tại của AZURE1 là 150.000đ, size được liệt kê là S, chất liệu lụa ạ.",
])
def test_backend_rejects_unsupported_llm_claims(monkeypatch, bad_reply):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(bad_reply))
    reply = nodes.generate_product_response_node(_state(
        message="mẫu này giá và size gì", sub_intent="product_price_size",
    ))["reply_message"]
    assert reply != bad_reply
    assert "150.000đ" in reply and "S" in reply
    assert "voucher" not in reply and "lụa" not in reply


def test_backend_checks_each_product_in_multi_reply(monkeypatch):
    products = [
        {"product_id": "1", "name": "FIRST1", "rental_price": 100000},
        {"product_id": "2", "name": "SECOND2", "rental_price": 200000},
    ]
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda product_id: {
        "product_id": str(product_id), "rental_price": 100000 if product_id == 1 else 200000,
    })
    good = "1. Giá thuê hiện tại của FIRST1 là 100.000đ ạ.\n2. Giá thuê hiện tại của SECOND2 là 200.000đ ạ."
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(good))
    state = _state("giá thuê 2 mẫu", "product_price", products)
    assert nodes.generate_product_response_node(state)["reply_message"] == good
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(good.splitlines()[0]))
    fallback = nodes.generate_product_response_node(state)["reply_message"]
    assert "FIRST1" in fallback and "SECOND2" in fallback


def test_changed_catalog_requires_both_values_and_sources(monkeypatch):
    product = {"product_id": "5313", "name": "AZURE1", "rental_price": 150000, "available_sizes": ["S"]}
    detail = {"product_id": "5313", "rental_price": 170000, "available_sizes": ["M"]}
    facts = build_product_facts([product], {"5313": detail}, ["price", "size"])
    assert not validate_product_fact_reply("Giá hiện tại của AZURE1 là 170.000đ, size M ạ.", facts, "giá và size")
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: detail)
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Giá trên thẻ của AZURE1 là 170.000đ, hiện tại là 150.000đ. "
        "Theo catalog hiện tại size M, thẻ ghi size S ạ."
    ))
    reply = nodes.generate_product_response_node(_state(
        "giá và size", "product_price_size", [product],
    ))["reply_message"]
    assert "170.000đ" in reply and "150.000đ" in reply
    assert "Thẻ đã hiển thị" in reply


def test_llm_changed_values_must_match_their_sources_and_time():
    product = {
        "product_id": "5313", "name": "AZURE1", "rental_price": 150000,
        "available_sizes": ["S"], "displayed_at": "2026-11-23T20:14:00",
    }
    detail = {"product_id": "5313", "rental_price": 170000, "available_sizes": ["M"]}
    facts = build_product_facts([product], {"5313": detail}, ["price", "size"])
    valid = (
        "Dạ, giá catalog hiện tại của AZURE1 là 170.000đ, thẻ đã hiển thị lúc 23/11/2026 20:14 là 150.000đ. "
        "Theo catalog hiện tại size M, còn trên thẻ đã hiển thị size S ạ."
    )
    assert validate_product_fact_reply(valid, facts, "giá và size")
    assert not validate_product_fact_reply(valid.replace("20:14", "20:15"), facts, "giá và size")
    assert not validate_product_fact_reply(valid.replace("170.000đ", "150.000đ", 1), facts, "giá và size")


def test_llm_wrong_yes_no_size_answer_is_rejected():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["S"]}
    detail = {"product_id": "5313", "available_sizes": ["S"]}
    facts = build_product_facts([product], {"5313": detail}, ["size"])
    assert not validate_product_fact_reply(
        "Dạ không ạ, theo catalog mẫu này được liệt kê size S.", facts, "có size S không",
    )
    assert not validate_product_fact_reply(
        "Theo catalog hiện tại size S được liệt kê, nhưng size S không có ạ.", facts, "có size S không",
    )


def test_missing_catalog_does_not_prove_a_size_is_absent():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["S"]}
    facts = build_product_facts([product], {"5313": None}, ["size"])
    assert not validate_product_fact_reply(
        "Dạ thẻ đã hiển thị size S, mình chưa xác minh size hiện tại; hiện không có size S ạ.",
        facts, "có size S không",
    )


def test_catalog_failure_uses_only_displayed_facts(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ mẫu này hiện có size S ạ."
    ))
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert "trên thẻ" in reply.lower()
    assert "chưa xác minh" in reply


def test_llm_can_word_a_displayed_only_size_cautiously(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    natural = "Dạ, thẻ đã hiển thị mẫu AZURE1 ghi size S; mình chưa xác minh được size hiện tại ạ."
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(natural))
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert reply == natural


@pytest.mark.parametrize("response", [None, SimpleNamespace(text="not json"), TimeoutError("timeout")])
def test_invalid_or_timed_out_llm_uses_backend_fallback(monkeypatch, response):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    def generate_content(**_):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert "Dạ đúng rồi" in reply and "size **S**" in reply
