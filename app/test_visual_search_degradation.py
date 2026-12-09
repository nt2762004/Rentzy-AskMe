"""Measured visual candidates remain usable when final verification fails."""

from io import BytesIO

from fastapi import UploadFile
import pytest

from app.agents.product import nodes as product_nodes
from app.agents.product import vision as vision_module
from app.agents.product.graph import run as run_product_agent
from app.api.v1 import products as products_api
from app.services.catalog_visual_retrieval import CatalogVisualCandidate
from app.services.session import SessionService


def _candidate(product_id: str, score: float) -> CatalogVisualCandidate:
    return CatalogVisualCandidate(
        product={
            "product_id": product_id,
            "name": f"Dress {product_id}",
            "brand_name": "Rentzy",
            "category": "dress",
            "rental_price": 200000,
            "available_sizes": ["M"],
            "primary_image_url": f"https://img.rentzy.vn/{product_id}.jpg",
            "detail_url": f"https://rentzy.vn/product/dress.prod.{product_id}",
        },
        score=score,
        rank=1,
        matched_image_url=f"https://img.rentzy.vn/{product_id}.jpg",
    )


def _prepare_vision(monkeypatch, candidates):
    monkeypatch.setattr(vision_module, "validate_and_process_image", lambda _: (b"image", "image/png"))
    monkeypatch.setattr(vision_module.catalog_fingerprint_service, "match_image", lambda _: None)
    monkeypatch.setattr(vision_module.catalog_visual_retrieval_service, "search", lambda *_, **__: candidates)
    monkeypatch.setattr(vision_module.settings, "CATALOG_RETRIEVAL_VLM_AMBIGUOUS_ONLY", True)


def test_verification_error_returns_high_scored_cards_without_claiming_a_match(monkeypatch):
    candidates = [_candidate("1", 0.92), _candidate("2", 0.91), _candidate("3", 0.86), _candidate("4", 0.2)]
    _prepare_vision(monkeypatch, candidates)
    monkeypatch.setattr(vision_module.visual_product_reranker, "rerank_products", lambda **_: (_ for _ in ()).throw(RuntimeError("offline")))

    result = vision_module.ProductVisionAnalyzer().analyze_image(b"image")

    assert result["visual_search_issue"] == "verification_unavailable"
    assert result["visual_result_type"] == "no_confident_match"
    assert result["rentzy_products"] == []
    assert [item["product_id"] for item in result["recommendation_products"]] == ["1", "2", "3"]
    assert [item["similarity_score"] for item in result["recommendation_products"]] == [0.92, 0.91, 0.86]
    assert all(item["match_type"] is None for item in result["recommendation_products"])


def test_verification_error_can_show_one_unique_high_scored_candidate(monkeypatch):
    analyzer = vision_module.ProductVisionAnalyzer()
    result = analyzer._build_scored_recommendations([_candidate("1", 0.9)], status="unavailable")
    assert [item["product_id"] for item in result["recommendation_products"]] == ["1"]
    assert result["rentzy_product"] is None


def test_embedding_error_without_score_does_not_invent_similar_cards(monkeypatch):
    _prepare_vision(monkeypatch, [])
    monkeypatch.setattr(vision_module.catalog_visual_retrieval_service, "search", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")))

    result = vision_module.ProductVisionAnalyzer().analyze_image(b"image")

    assert result["visual_search_issue"] == "retrieval_unavailable"
    assert result["recommendation_products"] == []
    assert result["rentzy_product"] is None


def test_explicit_non_fashion_result_does_not_show_embedding_candidates(monkeypatch):
    _prepare_vision(monkeypatch, [_candidate("1", 0.92), _candidate("2", 0.91)])
    monkeypatch.setattr(vision_module.visual_product_reranker, "rerank_products", lambda **_: [
        {"product_id": "1", "is_clothing_image": False, "rerank_score": 0.95},
    ])
    result = vision_module.ProductVisionAnalyzer().analyze_image(b"image")
    assert result["is_fashion_image"] is False
    assert result["rentzy_products"] == []
    assert result["recommendation_products"] == []


def test_product_agent_does_not_replace_failed_scored_search_with_unscored_catalog_items(monkeypatch):
    monkeypatch.setattr(product_nodes.product_vision_analyzer, "analyze_image", lambda **_: {
        "visual_result_type": "no_confident_match",
        "visual_search_issue": "verification_unavailable",
        "analysis": {},
        "recommendation_products": [],
    })
    monkeypatch.setattr(product_nodes, "find_rentzy_products", lambda *_, **__: (_ for _ in ()).throw(AssertionError("unscored search")))
    result = product_nodes.generate_product_response_node({
        "message": "tìm váy giống ảnh", "image_bytes": b"image", "collect_evidence": True,
    })
    assert result["recommendation_products"] == []
    assert result["reply_evidence"]["visual_search_issue"] == "verification_unavailable"


def test_product_graph_preserves_visual_issue_for_the_api(monkeypatch):
    monkeypatch.setattr(product_nodes.product_vision_analyzer, "analyze_image", lambda **_: {
        "visual_result_type": "no_confident_match",
        "visual_search_issue": "verification_unavailable",
        "analysis": {}, "recommendation_products": [],
    })
    result = run_product_agent({
        "session_id": "chat-graph-degraded", "message": "tìm mẫu giống ảnh",
        "image_bytes": b"image", "collect_evidence": True,
    })
    assert result["visual_search_issue"] == "verification_unavailable"
    assert result["reply_evidence"]["visual_search_issue"] == "verification_unavailable"


@pytest.mark.parametrize("writer_reply, writer_error", [
    ("Đây là mẫu tham khảo gần ảnh bạn gửi.", None),
    ("", "reply_generation_failed"),
])
def test_visual_api_returns_and_remembers_degraded_recommendations(monkeypatch, writer_reply, writer_error):
    store = SessionService.__new__(SessionService)
    store._redis_client = None
    store._memory_store = {}
    monkeypatch.setattr(products_api, "session_service", store)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda _: (b"image", "image/png"))
    card = {
        "product_id": "42", "name": "Dress 42", "brand_name": "Rentzy",
        "category": "dress", "rental_price": 200000,
        "available_sizes": ["M"], "primary_image_url": "https://img.rentzy.vn/42.jpg",
        "product_detail_url": "https://rentzy.vn/product/dress.prod.42",
        "similarity_score": 0.91,
    }
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "products": [], "recommendation_products": [card],
        "visual_result_type": "no_confident_match",
        "visual_search_issue": "verification_unavailable",
    })
    seen = {}

    def run_turn(*_, **kwargs):
        seen.update(kwargs["initial_evidence"])
        return {"reply_message": writer_reply, "reply_error": writer_error}

    monkeypatch.setattr(products_api, "run_turn_tasks", run_turn)
    result = products_api.visual_product_search(
        x_rentzy_session_token=None,
        image=UploadFile(filename="sample.png", file=BytesIO(b"image")),
        session_id="chat-degraded", message="", limit=4,
    )

    assert result.visual_search_issue == "verification_unavailable"
    assert result.reply_error == writer_error
    assert result.products == []
    assert [item.product_id for item in result.recommendation_products] == ["42"]
    assert seen["visual_search_issue"] == "verification_unavailable"
    stored = store.get_session("chat-degraded").product_contexts
    assert len(stored) == 1
    assert stored[0]["products"][0]["display_kind"] == "recommendation"


def test_visual_tool_timeout_contract_and_non_500_degradation(monkeypatch):
    from app.tools.registry import TOOL_REGISTRY

    definition = TOOL_REGISTRY.get("visual_catalog_search")
    assert definition is not None
    assert definition.timeout_seconds == 120.0

    node_result = product_nodes.generate_product_response_node({
        "session_id": "chat-timeout",
        "message": "tìm mẫu này",
        "operation_type": "visual_tool",
        "tool_result": {
            "status": "service_unavailable",
            "response_code": "TOOL_TIMEOUT",
            "data": {},
            "ui_actions": [],
        },
        "collect_evidence": True,
    })
    assert node_result["visual_result_type"] is None
    assert node_result["visual_search_issue"] == "processing_unavailable"

    store = SessionService.__new__(SessionService)
    store._redis_client = None
    store._memory_store = {}
    monkeypatch.setattr(products_api, "session_service", store)
    monkeypatch.setattr(products_api, "require_session_access", lambda *_, **__: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda _: (b"image", "image/png"))
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: node_result)
    monkeypatch.setattr(
        products_api,
        "run_turn_tasks",
        lambda *_, **__: {"reply_message": "Chưa xử lý được ảnh lúc này.", "reply_error": None},
    )

    response = products_api.visual_product_search(
        x_rentzy_session_token=None,
        image=UploadFile(filename="sample.png", file=BytesIO(b"image")),
        session_id="chat-timeout", message="", limit=4,
    )
    assert response.visual_result_type is None
    assert response.visual_search_issue == "processing_unavailable"
    assert response.products == []
