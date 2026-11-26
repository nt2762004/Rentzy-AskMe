"""Natural product wording must stay inside backend-verified facts."""

import json
import logging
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


def test_direct_assistant_wording_is_accepted_without_catalog_preamble(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    captured = []

    def generate_content(**kwargs):
        captured.append(kwargs)
        return _model_reply("Dạ đúng rồi, mẫu này chỉ được ghi size S thôi ạ.")

    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert reply == "Dạ đúng rồi, mẫu này chỉ được ghi size S thôi ạ."
    assert "không mở đầu bằng 'theo catalog'" in captured[0]["config"].system_instruction
    assert "Dữ kiện:" in captured[0]["contents"]


@pytest.mark.parametrize("question, wording", [
    ("mẫu này có size gì", "Dạ, chân váy này có size M ạ."),
    ("có mỗi size M hả", "Dạ đúng rồi, chân váy này chỉ có size M thôi ạ."),
])
def test_llm_can_answer_size_naturally_without_source_phrase(monkeypatch, caplog, question, wording):
    product = {
        "product_id": "5313", "name": "AZURE1 - Chân váy golf thun trơn co giãn",
        "available_sizes": ["M"],
    }
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["M"],
    })
    captured = []

    def generate_content(**kwargs):
        captured.append(kwargs["contents"])
        return _model_reply(wording)

    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    with caplog.at_level(logging.INFO):
        reply = nodes.generate_product_response_node(_state(question, products=[product]))["reply_message"]
    assert reply == wording
    assert "[ProductFactReply] source=llm" in caplog.text
    assert "product_id" not in captured[0]
    assert "available_sizes" not in captured[0]
    assert '"sizes_current": ["M"]' in captured[0]


def test_natural_size_reply_still_cannot_claim_stock():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["M"]}
    facts = build_product_facts([product], {"5313": product}, ["size"])
    assert validate_product_fact_reply("Dạ, mẫu này có size M ạ.", facts, "mẫu này size gì")
    assert not validate_product_fact_reply("Dạ, mẫu này còn size M trong kho ạ.", facts, "mẫu này size gì")
    assert not validate_product_fact_reply("Dạ, mẫu này có sẵn size M ạ.", facts, "mẫu này size gì")
    assert not validate_product_fact_reply("Dạ, mẫu này có size M, màu đỏ ạ.", facts, "mẫu này size gì")


def test_equivalent_size_questions_allow_different_valid_wording():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["M"]}
    facts = build_product_facts([product], {"5313": product}, ["size"])
    assert validate_product_fact_reply("Dạ mẫu này có size M ạ.", facts, "mẫu này có size gì")
    assert validate_product_fact_reply("Dạ, size M là size của mẫu này ạ.", facts, "size của mẫu này như thế nào")


def test_direct_price_reply_uses_verified_amount(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ, mẫu này thuê 150.000đ ạ."
    ))
    assert nodes.generate_product_response_node(_state(
        "mẫu này giá thuê nhiêu vậy", "product_price",
    ))["reply_message"] == "Dạ, mẫu này thuê 150.000đ ạ."


@pytest.mark.parametrize("wording", [
    "Dạ, mẫu này thuê 150k ạ.",
    "Dạ, mẫu này thuê 150 nghìn ạ.",
    "Dạ, giá thuê mẫu này là 0,15 triệu ạ.",
])
def test_llm_can_use_common_price_wording_with_the_same_amount(wording):
    product = {"product_id": "5313", "name": "AZURE1", "rental_price": 150000}
    facts = build_product_facts([product], {"5313": product}, ["price"])
    assert validate_product_fact_reply(wording, facts, "mẫu này thuê bao nhiêu")
    assert not validate_product_fact_reply(wording.replace("150", "250").replace("0,15", "0,25"), facts, "mẫu này thuê bao nhiêu")


def test_product_reply_uses_provider_compatible_deadline_and_safe_error_log(monkeypatch, caplog):
    class BadRequest(Exception):
        status = "INVALID_ARGUMENT"
        message = "Manually set deadline 6s is too short. Minimum allowed deadline is 10s. secret-example"

    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["M"], "rental_price": 150000,
    })
    observed = []

    def generate_content(**kwargs):
        observed.append(kwargs)
        raise BadRequest("customer@example.com secret-example")

    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    with caplog.at_level(logging.WARNING):
        reply = nodes.generate_product_response_node(_state("còn size nào"))["reply_message"]
    assert "chưa thể trả lời chính xác" in reply
    assert observed[0]["timeout"] >= 10
    assert "status=INVALID_ARGUMENT reason=deadline_below_provider_minimum" in caplog.text
    assert "customer@example.com" not in caplog.text
    assert "secret-example" not in caplog.text


def test_auth_error_uses_fallback_without_logging_credentials(monkeypatch, caplog):
    class AuthenticationError(Exception):
        status = "UNAUTHENTICATED"
        message = "API key not valid: secret-example"

    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["M"], "rental_price": 150000,
    })
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(
        AuthenticationError("secret-example")
    ))
    with caplog.at_level(logging.WARNING):
        reply = nodes.generate_product_response_node(_state("còn size nào"))["reply_message"]
    assert "chưa thể trả lời chính xác" in reply
    assert "status=UNAUTHENTICATED reason=api_key_rejected" in caplog.text
    assert "secret-example" not in caplog.text


def test_llm_can_answer_other_sizes_using_previous_user_size(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["M", "S"], "rental_price": 150000,
    })
    natural = "Dạ, ngoài size M, catalog hiện tại còn liệt kê size S cho AZURE1 ạ."
    prompts = []

    def generate_content(**kwargs):
        prompts.append(kwargs["contents"])
        return _model_reply(natural)

    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    state = _state("còn size nào khác không")
    state["referenced_products"][0]["available_sizes"] = ["M", "S"]
    state["chat_history"] = [
        {"role": "user", "content": "có mỗi size M hả"},
        {"role": "assistant", "content": "Theo catalog hiện tại size M và S."},
        {"role": "user", "content": "còn size nào khác không"},
    ]
    assert nodes.generate_product_response_node(state)["reply_message"] == natural
    assert '"compared_size": "M"' in prompts[0]
    assert "Theo catalog hiện tại size M và S." not in prompts[0]


def test_natural_catalog_wording_is_accepted_but_stock_wording_is_rejected():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["M"]}
    facts = build_product_facts([product], {"5313": product}, ["size"])
    question = "còn size nào khác không"
    assert validate_product_fact_reply(
        "Sản phẩm AZURE1 hiện chỉ được liệt kê size M.", facts, question,
    )
    assert not validate_product_fact_reply(
        "Sản phẩm AZURE1 hiện chỉ còn size M.", facts, question,
    )


def test_direct_size_wording_still_rejects_false_exclusivity_and_negation():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["M", "S"]}
    facts = build_product_facts([product], {"5313": product}, ["size"])
    assert not validate_product_fact_reply(
        "Dạ, mẫu này chỉ được ghi size M thôi ạ, size S được ghi.", facts, "có mỗi size M hả",
    )
    assert not validate_product_fact_reply(
        "Dạ, mẫu này không ghi size M ạ, mẫu được ghi size S.", facts, "có size M không",
    )


def test_size_confirmation_accepts_natural_wording_without_forced_yes_or_no():
    product = {"product_id": "5313", "name": "AZURE1", "available_sizes": ["M"]}
    facts = build_product_facts([product], {"5313": product}, ["size"])
    assert validate_product_fact_reply(
        "Dạ, mẫu này chỉ được ghi size M thôi ạ.", facts, "có mỗi size M hả",
    )
    assert validate_product_fact_reply(
        "Dạ đúng rồi, mẫu này chỉ được ghi size M thôi ạ.", facts, "có mỗi size M hả",
    )


def test_backend_rejects_wrong_single_size_confirmation(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S", "M"], "rental_price": 150000,
    })
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: _model_reply(
        "Dạ đúng rồi, theo catalog hiện tại mẫu này chỉ được liệt kê size S thôi ạ."
    ))
    reply = nodes.generate_product_response_node(_state())["reply_message"]
    assert "chưa thể trả lời chính xác" in reply
    assert "chỉ" not in reply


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
    assert "chưa thể trả lời chính xác" in reply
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
    assert "chưa thể trả lời chính xác" in fallback


def test_multi_product_reply_can_be_one_sentence_without_a_required_layout():
    products = [
        {"product_id": "1", "name": "FIRST1", "rental_price": 100000},
        {"product_id": "2", "name": "SECOND2", "rental_price": 200000},
    ]
    facts = build_product_facts(products, {"1": products[0], "2": products[1]}, ["price"])
    assert validate_product_fact_reply(
        "Dạ, FIRST1 thuê 100.000đ; SECOND2 thuê 200.000đ ạ.", facts, "giá hai mẫu bao nhiêu",
    )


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
    assert "chưa thể trả lời chính xác" in reply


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
    assert "chưa thể trả lời chính xác" in reply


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
    assert "chưa thể trả lời chính xác" in reply
