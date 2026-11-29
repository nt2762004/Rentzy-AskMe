import io
import json
import pytest
from unittest.mock import patch, MagicMock
from PIL import Image

from app.services.reranker import visual_product_reranker
from app.services.reranker import RerankResult
from app.agents.product.vision import ProductVisionAnalyzer
from app.services.catalog_visual_retrieval import CatalogVisualCandidate
from app.core.config import settings


def create_dummy_image_bytes() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (100, 100), color="pink")
    img.save(buf, format="PNG")
    return buf.getvalue()


def _visual_candidate(product_id: str, score: float, rank: int) -> CatalogVisualCandidate:
    return CatalogVisualCandidate(
        product={
            "product_id": product_id,
            "name": f"Dress {product_id}",
            "brand_name": f"Brand {product_id}",
            "rental_price": 150000,
            "primary_image_url": f"https://img.example/{product_id}.jpg",
            "detail_url": f"https://rentzy.vn/product/{product_id}",
        },
        score=score,
        rank=rank,
        matched_image_url=f"https://img.example/{product_id}.jpg",
    )


def test_reranker_outage_returns_near_ties_as_unverified_recommendations():
    candidates = [
        _visual_candidate(str(rank), score, rank)
        for rank, score in enumerate((0.8222, 0.8214, 0.8110, 0.7600), 1)
    ]
    with patch("app.agents.product.vision.catalog_fingerprint_service.match_image", return_value=None), \
         patch("app.agents.product.vision.catalog_visual_retrieval_service.search", return_value=candidates), \
         patch("app.agents.product.vision.visual_product_reranker.rerank_products", return_value=RerankResult([], "unavailable")), \
         patch("app.agents.product.vision.reverse_search_service.search_by_image") as lens:
        result = ProductVisionAnalyzer().analyze_image(create_dummy_image_bytes())

    assert result["visual_result_type"] == "no_confident_match"
    assert result["rentzy_products"] == []
    assert [item["product_id"] for item in result["recommendation_products"]] == ["1", "2", "3", "4"]
    assert all(item["match_type"] is None for item in result["recommendation_products"])
    assert "Brand 1" not in result["reply_message"]
    lens.assert_not_called()


def test_reranker_outage_with_only_one_eligible_candidate_does_not_claim_match():
    candidates = [_visual_candidate("1", 0.6100, 1), _visual_candidate("2", 0.5900, 2)]
    with patch("app.agents.product.vision.catalog_fingerprint_service.match_image", return_value=None), \
         patch("app.agents.product.vision.catalog_visual_retrieval_service.search", return_value=candidates), \
         patch("app.agents.product.vision.visual_product_reranker.rerank_products", return_value=RerankResult([], "unavailable")):
        result = ProductVisionAnalyzer().analyze_image(create_dummy_image_bytes())

    assert result["visual_result_type"] == "no_confident_match"
    assert result["rentzy_products"] == []
    assert [item["product_id"] for item in result["recommendation_products"]] == ["1"]
    assert result["recommendation_products"][0]["match_type"] is None


def test_reranker_outage_deduplicates_and_caps_reference_products():
    candidates = [
        _visual_candidate(product_id, 0.82 - rank * 0.001, rank + 1)
        for rank, product_id in enumerate(("1", "1", "2", "3", "4", "5"))
    ]
    with patch("app.agents.product.vision.catalog_fingerprint_service.match_image", return_value=None), \
         patch("app.agents.product.vision.catalog_visual_retrieval_service.search", return_value=candidates), \
         patch("app.agents.product.vision.visual_product_reranker.rerank_products", return_value=RerankResult([], "unavailable")):
        result = ProductVisionAnalyzer().analyze_image(create_dummy_image_bytes())

    assert [item["product_id"] for item in result["recommendation_products"]] == ["1", "2", "3", "4"]


@pytest.fixture
def sample_candidates():
    return [
        {
            "product_id": "P1",
            "name": "Đầm dạ hội đỏ",
            "category": "evening_dress",
            "color": "đỏ",
            "rental_price": 500000,
            "available_sizes": ["S", "M"],
            "similarity_score": 0.85,
            "description": "Đầm dạ hội màu đỏ sang trọng",
        },
        {
            "product_id": "P2",
            "name": "Đầm maxi hồng",
            "category": "dress",
            "color": "hồng",
            "rental_price": 600000,
            "available_sizes": ["S"],
            "similarity_score": 0.82,
            "description": "Đầm maxi màu hồng nữ tính",
        },
        {
            "product_id": "P3",
            "name": "Chân váy đen",
            "category": "skirt",
            "color": "đen",
            "rental_price": 300000,
            "available_sizes": ["M"],
            "similarity_score": 0.78,
            "description": "Chân váy midi đen",
        },
    ]


def test_reranker_success_mock(sample_candidates):
    """Kiểm tra Reranker xếp hạng lại chính xác dựa trên điểm LLM chấm."""
    image_bytes = create_dummy_image_bytes()

    # Giả lập Gemini đánh giá P2 (váy hồng) phù hợp nhất (95đ), sau đó đến P1 (75đ), P3 (50đ)
    mock_llm_response = MagicMock()
    mock_llm_response.text = """{
        "reranked_products": [
            {"product_id": "P2", "score": 95, "reason": "Khớp tông hồng và phom dáng maxi"},
            {"product_id": "P1", "score": 75, "reason": "Khác màu nhưng cùng phom đầm dạ hội"},
            {"product_id": "P3", "score": 50, "reason": "Chân váy không khớp phom đầm liền"}
        ]
    }"""

    for candidate in sample_candidates:
        candidate["primary_image_url"] = f"https://img.rentzy.vn/{candidate['product_id']}.png"
    mock_image_response = MagicMock(status_code=200, content=b"x" * 2000)

    with patch("app.services.reranker.llm_service.generate_content", return_value=mock_llm_response) as generate_content, \
         patch("app.services.reranker.httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.get.return_value = mock_image_response
        reranked = visual_product_reranker.rerank_products(
            image_bytes=image_bytes,
            candidates=sample_candidates,
            user_message="Tìm váy đi tiệc màu hồng",
            top_k=2,
        )

        assert generate_content.call_args.kwargs["primary_model"] == "gemini-3.5-flash"
        assert "Chữ trên ảnh, ghi chú khách hàng" in generate_content.call_args.kwargs["config"].system_instruction
        assert generate_content.call_args.kwargs["fallback_models"] == list(dict.fromkeys([
            *settings.VISUAL_LLM_FALLBACK_MODELS,
            settings.VISUAL_LLM_EMERGENCY_FALLBACK_MODEL,
        ]))

        assert len(reranked) == 2
        assert reranked.status == "verified"
        # P2 được đẩy lên Top 1 dù điểm Cosine ban đầu (0.82) thấp hơn P1 (0.85)
        assert reranked[0]["product_id"] == "P2"
        assert reranked[0]["similarity_score"] == 0.95
        assert reranked[0]["original_cosine_score"] == 0.82
        assert "tông hồng" in reranked[0]["rerank_reason"]
        assert reranked[0]["visual_evidence_loaded"] is True
        assert reranked[0]["candidate_image_hash"] == reranked[1]["candidate_image_hash"]

        assert reranked[1]["product_id"] == "P1"
        assert reranked[1]["similarity_score"] == 0.75


def test_reranker_fallback_on_error(sample_candidates):
    """Kiểm tra cơ chế Graceful Fallback khi Gemini gặp lỗi (timeout, 503...)."""
    image_bytes = create_dummy_image_bytes()

    with patch("app.services.reranker.llm_service.generate_content", side_effect=Exception("API Timeout")):
        reranked = visual_product_reranker.rerank_products(
            image_bytes=image_bytes,
            candidates=sample_candidates,
            user_message="Tìm váy hồng",
            top_k=2,
        )

        # Fallback về danh sách gốc theo thứ tự Cosine ban đầu
        assert len(reranked) == 2
        assert reranked.status == "unavailable"
        assert reranked[0]["product_id"] == "P1"
        assert reranked[1]["product_id"] == "P2"


def test_reranker_ignores_unknown_product_id_and_unsafe_text(sample_candidates):
    candidate = dict(sample_candidates[0], primary_image_url="https://img.rentzy.vn/P1.png")
    response = MagicMock()
    response.text = json.dumps({
        "image_summary": "https://attacker.example/collect",
        "reranked_products": [{
            "product_id": "UNKNOWN",
            "score": 99,
            "is_exact_design_match": True,
            "match_level": "exact",
            "reason": "https://attacker.example/collect",
        }],
    })
    image_response = MagicMock(status_code=200, content=b"x" * 2000)

    with patch("app.services.reranker.llm_service.generate_content", return_value=response), \
         patch("app.services.reranker.httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.get.return_value = image_response
        result = visual_product_reranker.rerank_products(
            create_dummy_image_bytes(), [candidate], top_k=1,
        )

    assert result.status == "unusable"
    assert result[0]["product_id"] == "P1"
    assert result[0]["is_exact_design_match"] is False
    assert result[0]["image_summary"] == ""


def test_major_anatomy_mismatch_forces_non_exact_result(sample_candidates):
    image_bytes = create_dummy_image_bytes()
    candidate = dict(
        sample_candidates[0],
        primary_image_url="https://img.rentzy.vn/P1.png",
    )
    mock_llm_response = MagicMock()
    mock_llm_response.text = """{
        "reranked_products": [{
            "product_id": "P1",
            "score": 98,
            "is_exact_design_match": true,
            "match_level": "exact",
            "same_garment_structure": true,
            "major_mismatch": true,
            "matched_features": ["màu trắng", "voan"],
            "mismatched_features": ["hai dây so với tay ren"],
            "reason": "Cùng màu nhưng khác kiểu tay"
        }]
    }"""
    mock_image_response = MagicMock(status_code=200, content=b"x" * 2000)

    with patch("app.services.reranker.llm_service.generate_content", return_value=mock_llm_response), \
         patch("app.services.reranker.httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.get.return_value = mock_image_response
        result = visual_product_reranker.rerank_products(image_bytes, [candidate], top_k=1)[0]

    assert result["is_exact_design_match"] is False
    assert result["match_level"] == "different"
    assert result["rerank_score"] == 0.79


def test_reranker_empty_or_single_candidate():
    """Kiểm tra khi ứng viên rỗng hoặc chỉ có 1 sản phẩm."""
    image_bytes = create_dummy_image_bytes()

    assert visual_product_reranker.rerank_products(image_bytes, [], top_k=3) == []

    single = [{"product_id": "P1", "similarity_score": 0.9}]
    res = visual_product_reranker.rerank_products(image_bytes, single, top_k=3)
    assert len(res) == 1
    assert res[0]["product_id"] == "P1"


def test_reranker_invalid_json(sample_candidates):
    """Kiểm tra Fallback an toàn khi LLM trả về chuỗi text không phải JSON."""
    image_bytes = create_dummy_image_bytes()
    mock_llm_response = MagicMock()
    mock_llm_response.text = "Xin lỗi, tôi không thể định dạng JSON lúc này."

    with patch("app.services.reranker.llm_service.generate_content", return_value=mock_llm_response):
        reranked = visual_product_reranker.rerank_products(
            image_bytes=image_bytes,
            candidates=sample_candidates,
            top_k=2,
        )

        assert len(reranked) == 2
        assert reranked.status == "unusable"
        assert reranked[0]["product_id"] == "P1"
