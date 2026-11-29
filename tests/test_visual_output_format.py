"""Visual analysis returns facts; the shared reply writer owns customer prose."""

from pathlib import Path

from app.agents.product.vision import ProductVisionAnalyzer


def test_exact_match_returns_structured_facts_without_agent_prose():
    product = {
        "product_id": "LV-1",
        "name": "Đầm ngắn",
        "brand_name": "La Vierge",
        "rental_price": 2_190_000,
        "match_type": "exact",
        "is_exact_design_match": True,
    }
    result = ProductVisionAnalyzer()._build_catalog_result(
        product=product,
        products=[product],
        confidence=1.0,
        decision_reason="catalog_fingerprint_exact",
        elapsed_ms=1.0,
    )

    assert result["visual_result_type"] == "exact_match"
    assert result["reply_message"] == ""
    assert result["rentzy_product"]["rental_price"] == 2_190_000
    assert result["analysis"]["brand_verified"] is True


def test_no_match_returns_structured_status_for_shared_reply_writer():
    result = ProductVisionAnalyzer()._build_scored_recommendations([], status="unavailable")

    assert result["visual_result_type"] == "no_confident_match"
    assert result["visual_search_issue"] == "verification_unavailable"
    assert result["rentzy_products"] == []
    assert result["recommendation_products"] == []
    assert result["reply_message"] == ""


def test_product_card_does_not_render_internal_rerank_reason():
    widget_path = Path(__file__).resolve().parents[1] / "static" / "js" / "rentzy-widget.js"
    widget_source = widget_path.read_text(encoding="utf-8")

    assert "p.rerank_reason ?" not in widget_source
