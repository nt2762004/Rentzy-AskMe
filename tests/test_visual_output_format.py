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


def test_catalog_detail_and_pipeline_hydrate_independent_availability(monkeypatch):
    from io import BytesIO
    import httpx
    from fastapi import UploadFile
    from app.api.v1 import products as products_api
    from app.services import rentzy_catalog, visual_catalog_pipeline
    from app.services.session import SessionService

    def fake_transport(request):
        pid = request.url.path.rsplit("/", 1)[-1]
        if pid == "101":
            return httpx.Response(200, json={"id": 101, "name": "Mau Co San", "attributeSerials": [{"size": "M", "serials": ["1"]}]})
        if pid == "102":
            return httpx.Response(200, json={"id": 102, "name": "Mau Sap Ve", "isComing": True, "attributeSerials": [{"size": "S", "serials": ["2"]}]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(fake_transport)) as client:
        avail = rentzy_catalog.rentzy_catalog_service.get_product_by_id(101, client=client)
        coming = rentzy_catalog.rentzy_catalog_service.get_product_by_id(102, client=client)
    assert avail["is_coming"] is False and avail["availability_status"] == "available"
    assert coming["is_coming"] is True and coming["availability_status"] == "coming_soon"

    monkeypatch.setattr(
        visual_catalog_pipeline.product_vision_analyzer,
        "analyze_image",
        lambda **_: {
            "visual_result_type": "no_confident_match",
            "is_fashion_image": True,
            "analysis": {},
            "recommendation_products": [
                {"product_id": "101", "name": "Mau Co San", "rental_price": 300000, "similarity_score": 0.72},
                {"product_id": "102", "name": "Mau Sap Ve", "rental_price": 400000, "similarity_score": 0.71},
                {"product_id": "103", "name": "Mau Loi", "rental_price": 500000, "similarity_score": 0.65},
            ],
        },
    )
    monkeypatch.setattr(
        visual_catalog_pipeline.rentzy_catalog_service,
        "get_product_by_id",
        lambda pid: {
            101: {"product_id": 101, "available_sizes": ["M"], "is_coming": False, "availability_status": "available"},
            102: {"product_id": 102, "available_sizes": ["S"], "is_coming": True, "availability_status": "coming_soon"},
        }.get(pid),
    )

    pipeline_out = visual_catalog_pipeline.run_visual_catalog_pipeline(
        image_bytes=b"img", message="", constraints={}, limit=4,
    )
    recs = pipeline_out["recommendation_products"]
    assert [(r["product_id"], r["is_coming"], r["availability_status"]) for r in recs] == [
        ("101", False, "available"),
        ("102", True, "coming_soon"),
        ("103", None, None),
    ]

    store = SessionService.__new__(SessionService)
    store._redis_client = None
    store._memory_store = {}
    monkeypatch.setattr(products_api, "session_service", store)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda _: (b"image", "image/png"))
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "products": [
            {
                "product_id": "101", "name": "Mau Co San", "category": "dress",
                "rental_price": 300000, "similarity_score": 0.91,
                "is_coming": False, "availability_status": "available",
            },
            {
                "product_id": "102", "name": "Mau Sap Ve", "category": "dress",
                "rental_price": 400000, "similarity_score": 0.88,
                "is_coming": True, "availability_status": "coming_soon",
            },
        ],
        "recommendation_products": [],
        "visual_result_type": "similar_match",
    })
    seen = {}

    def fake_turn(*_, **kwargs):
        seen.update(kwargs["initial_evidence"])
        return {"reply_message": "Đã kiểm tra trạng thái hàng.", "reply_error": None}

    monkeypatch.setattr(products_api, "run_turn_tasks", fake_turn)
    resp = products_api.visual_product_search(
        x_rentzy_session_token=None,
        image=UploadFile(filename="sample.png", file=BytesIO(b"image")),
        session_id="chat-availability-evidence", message="", limit=4,
    )

    assert [(p.product_id, p.is_coming, p.availability_status) for p in resp.products] == [
        ("101", False, "available"),
        ("102", True, "coming_soon"),
    ]
    assert [(p["product_id"], p["is_coming"], p["availability_status"]) for p in seen["products"]] == [
        ("101", False, "available"),
        ("102", True, "coming_soon"),
    ]
