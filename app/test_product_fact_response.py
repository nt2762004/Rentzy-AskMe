"""Product facts are selected by backend; the model owns the wording."""

import json
from types import SimpleNamespace

from app.agents.product import nodes
from app.services.product_fact_response import build_product_facts
from app.services.reply_writer import SAFE_REPLY_FALLBACK


def _state(message="m?u n?y c? size g?", sub_intent="product_size", products=None):
    return {
        "message": message, "sub_intent": sub_intent,
        "referenced_products": products if products is not None else [{
            "product_id": "5313", "name": "AZURE1", "available_sizes": ["S"],
            "rental_price": 150000, "displayed_at": "2026-11-23T20:14:00",
        }],
    }


def test_backend_keeps_current_and_displayed_values_separate(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["M"], "rental_price": 170000,
    })
    result = nodes.generate_product_response_node({
        **_state("gi? v? size m?u n?y", "product_price_size"), "collect_evidence": True,
    })
    facts = result["reply_evidence"]["facts"][0]
    assert facts["sizes_current"] == ["M"]
    assert facts["sizes_displayed"] == ["S"]
    assert facts["price_current"] == 170000
    assert facts["price_displayed"] == 150000
    assert result["reply_message"] == ""


def test_model_receives_selected_facts_and_chooses_its_own_words(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: {
        "product_id": "5313", "available_sizes": ["S"], "rental_price": 150000,
    })
    calls = []
    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"reply_message": "M?u n?y c? size S ?."}, ensure_ascii=False))
    monkeypatch.setattr(nodes.llm_service, "generate_content", generate_content)
    result = nodes.generate_product_response_node(_state())
    assert result["reply_message"] == "M?u n?y c? size S ?."
    assert result["reply_error"] is None
    evidence = json.loads(calls[0]["contents"])["evidence"]
    assert evidence[0]["kind"] == "product_facts"
    assert evidence[0]["facts"][0]["sizes_current"] == ["S"]


def test_writer_failure_is_an_error_and_does_not_replace_facts(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    monkeypatch.setattr(nodes.llm_service, "generate_content", lambda **_: (_ for _ in ()).throw(TimeoutError()))
    result = nodes.generate_product_response_node(_state())
    assert result["reply_message"] == SAFE_REPLY_FALLBACK
    assert result["reply_error"] == "reply_generation_failed"
    assert result["reply_evidence"]["facts"][0]["sizes_displayed"] == ["S"]


def test_missing_reference_is_structured_clarification():
    result = nodes.generate_product_response_node({
        **_state(products=[]), "collect_evidence": True,
    })
    assert result["reply_evidence"]["status"] == "unresolved_product"
    assert result["need_clarification"] is True


def test_multiple_products_keep_individual_facts(monkeypatch):
    monkeypatch.setattr(nodes.rentzy_catalog_service, "get_product_by_id", lambda _: None)
    products = [
        {"product_id": "1", "name": "M?u A", "rental_price": 100000},
        {"product_id": "2", "name": "M?u B", "rental_price": 200000},
    ]
    result = nodes.generate_product_response_node({
        **_state("gi? hai m?u", "product_price", products), "collect_evidence": True,
    })
    assert [item["name"] for item in result["reply_evidence"]["facts"]] == ["M?u A", "M?u B"]


def test_product_facts_keep_live_and_displayed_availability():
    facts = build_product_facts(
        [{"product_id": "102", "name": "Mau A", "is_coming": True, "availability_status": "coming_soon"}],
        {"102": {"product_id": "102", "is_coming": False, "availability_status": "available"}},
        ["size"],
    )
    assert facts[0]["availability_current"] == "available"
    assert facts[0]["availability_displayed"] == "coming_soon"
