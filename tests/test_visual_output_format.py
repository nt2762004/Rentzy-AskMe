"""The visual result should show customer-facing information, not match internals."""

from pathlib import Path

from app.agents.product.vision import ProductVisionAnalyzer


def test_exact_match_reply_omits_duplicate_catalog_status_and_price():
    reply = ProductVisionAnalyzer().format_analysis_reply({
        "is_fashion_image": True,
        "brand_or_designer": "La Vierge",
        "model_name": "Đầm ngắn",
        "visual_result_type": "exact_match",
        "rentzy_product": {"rental_price": 2190000, "match_type": "exact"},
    })

    assert "Mẫu thiết kế / BST" in reply
    assert "Tủ đồ Rentzy" not in reply
    assert "2,190,000" not in reply


def test_no_match_reply_retains_clear_customer_message():
    reply = ProductVisionAnalyzer().format_analysis_reply({
        "is_fashion_image": True,
        "brand_or_designer": "External Brand",
        "model_name": "External Dress",
        "visual_result_type": "no_confident_match",
    })

    assert "Mình chưa xác nhận được mẫu này trong catalog Rentzy." in reply
    assert "Tủ đồ Rentzy" not in reply


def test_product_card_does_not_render_internal_rerank_reason():
    widget_path = Path(__file__).resolve().parents[1] / "static" / "js" / "rentzy-widget.js"
    widget_source = widget_path.read_text(encoding="utf-8")

    assert 'p.rerank_reason ?' not in widget_source
