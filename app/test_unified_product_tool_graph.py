from app.agents.product.graph import run
from app.services import visual_catalog_pipeline


def test_visual_request_executes_one_internal_visual_tool(monkeypatch):
    calls = []

    def fake_pipeline(**kwargs):
        calls.append(kwargs)
        return {
            "visual_result_type": "exact_match",
            "visual_search_issue": None,
            "is_fashion_image": True,
            "products": [{
                "product_id": "5313", "name": "DAISY17", "category": "Đầm",
                "rental_price": 420000, "available_sizes": ["M"],
                "similarity_score": 1.0,
            }],
            "recommendation_products": [],
            "provider": "test_visual_pipeline",
        }

    monkeypatch.setattr(visual_catalog_pipeline, "run_visual_catalog_pipeline", fake_pipeline)
    result = run({
        "session_id": "unified-visual-tool",
        "message": "mẫu này",
        "image_bytes": b"image-bytes",
        "image_mime_type": "image/jpeg",
        "collect_evidence": True,
    })

    assert len(calls) == 1
    assert result["visual_result_type"] == "exact_match"
    assert result["reply_evidence"]["kind"] == "visual_search"
    assert result["products"][0]["product_id"] == "5313"
