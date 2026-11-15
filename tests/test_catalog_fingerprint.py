import hashlib
import io
from dataclasses import replace
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.agents.product.nodes import generate_product_response_node
from app.agents.product.vision import ProductVisionAnalyzer
from app.services.catalog_fingerprint import (
    CatalogFingerprintEntry,
    CatalogFingerprintMatch,
    CatalogFingerprintService,
    encode_hashes,
    fingerprint_version,
)
from app.services.rentzy_catalog import (
    catalog_model_name_similarity,
    has_corroborated_exact_identity,
)
from app.services.visual_fingerprint import build_perceptual_hashes


def _png_bytes(size=(208, 308), color="white"):
    buffer = io.BytesIO()
    Image.new("RGB", size, color=color).save(buffer, format="PNG")
    return buffer.getvalue()


def _entry(image_bytes):
    return CatalogFingerprintEntry(
        product_id="11015",
        product_name="AAIA1 - Vanessa Set trắng",
        brand_id="466",
        brand_name="aaia.stusios",
        category="Set đồ",
        image_url="https://img.rentzy.vn/aaia.png",
        image_role="primary",
        content_sha256=hashlib.sha256(image_bytes).hexdigest(),
        perceptual_hashes=build_perceptual_hashes(image_bytes),
        detail_url="https://rentzy.vn/product/aaia1.prod.11015",
        primary_image_url="https://img.rentzy.vn/aaia.png",
        image_urls=(),
        description="Set trắng",
        rental_price=500000,
        sale_price=None,
    )


def _loaded_service(entry):
    service = CatalogFingerprintService()
    service._entries = (entry,)
    service._by_sha = {entry.content_sha256: (entry,)}
    service._loaded = True
    return service


def test_exact_catalog_bytes_return_authoritative_brand():
    image = _png_bytes()
    match = _loaded_service(_entry(image)).match_image(image)

    assert match is not None
    assert match.exact_bytes is True
    assert match.product["brand_name"] == "aaia.stusios"


def test_visual_match_reply_omits_repeated_catalog_summary():
    reply = ProductVisionAnalyzer().format_analysis_reply({
        "is_fashion_image": True,
        "visual_result_type": "exact_match",
        "brand_or_designer": "Brand A",
        "model_name": "Dress A",
        "rentzy_product": {"name": "Dress A", "rental_price": 150000},
    })

    assert reply == "**Đã tìm thấy đúng mẫu tại Rentzy**"


def test_visual_similar_reply_does_not_claim_an_exact_match():
    reply = ProductVisionAnalyzer().format_analysis_reply({
        "is_fashion_image": True,
        "visual_result_type": "similar_match",
        "rentzy_product": {"name": "Dress A"},
    })

    assert reply == "**Tìm thấy mẫu tương tự tại Rentzy**"


def test_visual_no_match_reply_keeps_clear_result_without_catalog_section():
    reply = ProductVisionAnalyzer().format_analysis_reply({
        "is_fashion_image": True,
        "visual_result_type": "no_confident_match",
        "brand_or_designer": "Brand A",
        "model_name": "Dress A",
        "recommendation_products": [{"name": "Dress B"}],
    })

    assert "Chưa xác nhận được đúng mẫu" in reply
    assert "thiết kế tham khảo" in reply
    assert "Brand A" not in reply
    assert "Dress A" not in reply
    assert "Google Lens" not in reply


def test_visual_no_match_without_recommendations_asks_for_a_clearer_photo():
    reply = ProductVisionAnalyzer().format_analysis_reply({
        "is_fashion_image": True,
        "visual_result_type": "no_confident_match",
        "brand_or_designer": "Unverified Brand",
        "model_name": "Unverified Dress",
    })

    assert "gửi ảnh rõ hơn" in reply
    assert "Unverified Brand" not in reply
    assert "Unverified Dress" not in reply


def test_visual_fallback_recommendations_use_the_same_customer_facing_copy():
    analysis = {
        "is_fashion_image": True,
        "visual_result_type": "no_confident_match",
        "brand_or_designer": "Unverified Brand",
        "model_name": "Unverified Dress",
    }
    vision_result = {
        "visual_result_type": "no_confident_match",
        "analysis": analysis,
        "reply_message": ProductVisionAnalyzer().format_analysis_reply(analysis),
    }
    recommendation = {
        "product_id": "123",
        "name": "Reference Dress",
        "primary_image_url": "https://img.rentzy.vn/reference.jpg",
        "detail_url": "https://rentzy.vn/product/reference.prod.123",
    }
    with patch(
        "app.agents.product.nodes.product_vision_analyzer.analyze_image",
        return_value=vision_result,
    ), patch(
        "app.agents.product.nodes.find_rentzy_products",
        return_value=[recommendation],
    ), patch(
        "app.agents.product.nodes._build_visual_recommendation_query",
        return_value="dress",
    ):
        result = generate_product_response_node({"image_bytes": b"image", "message": ""})

    assert result["visual_result_type"] == "no_confident_match"
    assert result["products"] == []
    assert len(result["recommendation_products"]) == 1
    assert "thiết kế tham khảo" in result["reply_message"]
    assert "Unverified Brand" not in result["reply_message"]


def test_resized_catalog_image_matches_perceptual_fingerprint():
    original = _png_bytes()
    with Image.open(io.BytesIO(original)) as image:
        resized_buffer = io.BytesIO()
        image.resize((416, 616)).save(resized_buffer, format="JPEG", quality=82)
    match = _loaded_service(_entry(original)).match_image(resized_buffer.getvalue())

    assert match is not None
    assert match.exact_bytes is False
    assert match.evidence_source == "regional_perceptual_match"


def test_catalog_composite_matches_standalone_region():
    standalone = Image.new("RGB", (240, 360), color="white")
    draw = ImageDraw.Draw(standalone)
    draw.rectangle((35, 20, 205, 335), outline="black", width=8)
    draw.polygon([(120, 35), (55, 300), (190, 300)], fill="gray", outline="black")
    draw.line((40, 95, 200, 235), fill="black", width=7)

    standalone_buffer = io.BytesIO()
    standalone.save(standalone_buffer, format="PNG")

    composite = Image.new("RGB", (480, 360), color="black")
    composite.paste(standalone, (0, 0))
    other = Image.new("RGB", (240, 360), color="gray")
    other_draw = ImageDraw.Draw(other)
    other_draw.ellipse((20, 40, 220, 320), fill="white", outline="black", width=6)
    composite.paste(other, (240, 0))
    composite_buffer = io.BytesIO()
    composite.save(composite_buffer, format="PNG")

    match = _loaded_service(_entry(composite_buffer.getvalue())).match_image(
        standalone_buffer.getvalue()
    )

    assert match is not None
    assert match.product["product_id"] == "11015"
    assert match.evidence_source == "regional_perceptual_match"
    assert match.matched_regions >= 1


def test_fingerprint_payload_records_current_algorithm_version():
    payload = encode_hashes(build_perceptual_hashes(_png_bytes()))

    assert fingerprint_version(payload) == 2
    assert fingerprint_version('["1"]') == 1


def test_reranker_verdict_alone_cannot_claim_exact_identity():
    candidate = {
        "is_exact_design_match": True,
        "match_level": "exact",
        "same_garment_structure": True,
        "major_mismatch": False,
    }

    assert has_corroborated_exact_identity(candidate, ["model_name_match"]) is False
    assert has_corroborated_exact_identity(candidate, ["exact_image_bytes"]) is True
    assert has_corroborated_exact_identity(
        candidate,
        ["catalog_fingerprint_recall", "model_name_match"],
    ) is True
    assert has_corroborated_exact_identity(candidate, ["catalog_embedding_match"]) is False
    assert has_corroborated_exact_identity(
        candidate,
        ["catalog_embedding_match", "same_lookbook"],
    ) is True


def test_rejected_fingerprint_is_retained_as_non_authoritative_recall():
    image = _png_bytes(color="gray")
    first = _entry(_png_bytes(color="white"))
    second = replace(
        _entry(_png_bytes(color="black")),
        product_id="11016",
        product_name="Other product",
        image_url="https://img.rentzy.vn/other.png",
    )
    service = CatalogFingerprintService()
    service._entries = (first, second)
    service._by_sha = {}
    service._loaded = True

    with patch(
        "app.services.catalog_fingerprint.regional_hash_match_stats",
        side_effect=[(18, 0), (18, 0)],
    ):
        match = service.match_image(image)
        recall = service.recall_image(image)

    assert match is None
    assert [candidate.product["product_id"] for candidate in recall] == ["11015", "11016"]
    assert recall[0].distance == 18
    assert recall[0].product["fingerprint_image_url"] == first.image_url


def test_catalog_model_name_similarity_tolerates_minor_spelling_drift():
    score, matched_tokens = catalog_model_name_similarity(
        "La Tierra Misma Draped Mini Dress",
        "LAVIE20* - Dam ngan ta dai La Tierra Missa kem",
    )

    assert matched_tokens >= 2
    assert score >= 0.72


def test_wrong_lens_brand_can_be_corrected_by_catalog_recall_and_model_name():
    from app.services.rentzy_catalog import rentzy_catalog_service

    true_product = {
        "product_id": 12020,
        "name": "LAVIE20* - Dam ngan ta dai La Tierra Missa kem",
        "brand_id": 501,
        "brand_name": "La Vierge",
        "category": "Dam",
        "description": "Dam corset ta dai",
        "primary_image_url": "https://img.rentzy.vn/lavie20-main.jpg",
        "image_urls": ["https://img.rentzy.vn/lavie20-lookbook.jpg"],
        "fingerprint_image_url": "https://img.rentzy.vn/lavie20-lookbook.jpg",
        "catalog_recall_distance": 18,
        "catalog_recall_regions": 0,
        "detail_url": "https://rentzy.vn/product/lavie20.prod.12020",
        "rental_price": 2190000,
        "similarity_score": 0.0,
    }
    wrong_brand_product = {
        "product_id": 999,
        "name": "LALLEE34 - Echo Dress",
        "brand_id": 107,
        "brand_name": "L'allee",
        "category": "Dam",
        "description": "Dam dai kem",
        "primary_image_url": "https://img.rentzy.vn/wrong.jpg",
        "image_urls": [],
        "detail_url": "https://rentzy.vn/product/wrong.prod.999",
        "rental_price": 1000000,
        "similarity_score": 0.0,
    }

    def fake_search(query, **_kwargs):
        if "allee" in normalize_for_test(query):
            return [dict(wrong_brand_product)]
        if "tierra" in normalize_for_test(query):
            return [dict(true_product)]
        return []

    def fake_rerank(*, candidates, **_kwargs):
        selected = dict(next(item for item in candidates if item["product_id"] == 12020))
        selected.update({
            "rerank_score": 0.97,
            "similarity_score": 0.97,
            "is_exact_design_match": True,
            "match_level": "exact",
            "same_garment_structure": True,
            "major_mismatch": False,
        })
        return [selected]

    def normalize_for_test(value):
        return str(value).lower().replace("'", "")

    analysis = {
        "brand_or_designer": "L'allee",
        "brand_evidence_source": "google_lens",
        "brand_confidence": 0.80,
        "brand_verified": True,
        "is_in_rentzy": True,
        "model_name": "La Tierra Misma Draped Mini Dress",
        "category": "Dam corset",
        "main_color": "kem",
        "standout_details": ["corset", "ta dai"],
        "catalog_recall_candidates": [dict(true_product)],
    }

    with patch.object(rentzy_catalog_service, "search_products", side_effect=fake_search), patch(
        "app.services.rentzy_catalog.visual_fingerprint_service.rank_products",
        return_value=[],
    ), patch(
        "app.services.rentzy_catalog.visual_product_reranker.rerank_products",
        side_effect=fake_rerank,
    ):
        grounded = rentzy_catalog_service.ground_product(
            analysis,
            image_bytes=_png_bytes(),
        )

    assert grounded is not None
    assert grounded["product_id"] == 12020
    assert grounded["brand"] == "La Vierge"
    assert grounded["brand_override_allowed"] is True
    assert set(grounded["brand_override_evidence"]) >= {
        "catalog_fingerprint_recall",
        "model_name_match",
    }


def test_grounding_returns_verified_catalog_product_without_reranker():
    from app.services.rentzy_catalog import rentzy_catalog_service

    result = rentzy_catalog_service.ground_product({
        "brand_or_designer": "aaia.stusios",
        "brand_evidence_source": "perceptual_image_match",
        "brand_verified": True,
        "verified_catalog_product": _entry(_png_bytes()).as_product(),
    })

    assert result["product_id"] == "11015"
    assert result["brand"] == "aaia.stusios"
    assert result["is_exact_design_match"] is True
    assert result["confidence_score"] == 1.0


def test_catalog_match_skips_lens_and_gemini():
    from app.agents.product.vision import ProductVisionAnalyzer

    product = _entry(_png_bytes()).as_product()
    match = CatalogFingerprintMatch(
        product=product,
        related_products=(),
        distance=0,
        exact_bytes=True,
        evidence_source="exact_image_bytes",
    )

    with patch(
        "app.agents.product.vision.catalog_fingerprint_service.match_image",
        return_value=match,
    ), patch(
        "app.agents.product.vision.reverse_search_service.search_by_image",
        side_effect=AssertionError("Google Lens must not run for a verified catalog image"),
    ), patch(
        "app.agents.product.vision.catalog_visual_retrieval_service.search",
        side_effect=AssertionError("Embedding retrieval must not run for exact image bytes"),
    ):
        result = ProductVisionAnalyzer().analyze_image(_png_bytes())

    assert result["analysis"]["brand_or_designer"] == "aaia.stusios"
    assert result["rentzy_product"]["product_id"] == "11015"
    assert result["brand_confidence"] == 1.0


def test_compact_entries_share_one_product_metadata_instance():
    from app.services.catalog_fingerprint import CatalogProductMetadata

    product = CatalogProductMetadata(
        product_id="product-1",
        product_name="Shared product",
        brand_id="brand-1",
        brand_name="Shared brand",
        category="Dress",
        detail_url="https://rentzy.vn/product/product-1",
        primary_image_url="https://img.rentzy.vn/primary.jpg",
        image_urls=("https://img.rentzy.vn/alternate.jpg",),
        description="Metadata is stored once per product.",
        rental_price=100000,
        sale_price=200000,
    )
    first = CatalogFingerprintEntry(
        product=product,
        image_url="https://img.rentzy.vn/primary.jpg",
        image_role="primary",
        content_sha256="a" * 64,
        perceptual_hashes=(1, 2),
    )
    second = CatalogFingerprintEntry(
        product=product,
        image_url="https://img.rentzy.vn/alternate.jpg",
        image_role="alternate",
        content_sha256="b" * 64,
        perceptual_hashes=(3, 4),
    )

    assert first.product is second.product
    assert first.as_product()["description"] == "Metadata is stored once per product."
    assert second.as_product()["product_id"] == "product-1"
