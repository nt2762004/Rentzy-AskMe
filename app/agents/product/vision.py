"""Catalog-first visual product resolution for the Rentzy Product Agent."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.services.catalog_fingerprint import catalog_fingerprint_service
from app.services.catalog_visual_retrieval import catalog_visual_retrieval_service
from app.services.embedder import validate_and_process_image
from app.services.reranker import visual_product_reranker
from app.services.reverse_image import (
    is_invalid_brand_name,
    is_invalid_model_name,
    reverse_search_service,
)


logger = logging.getLogger(__name__)


class ProductVisionAnalyzer:
    """Resolve user images without allowing inferred brands to override catalog data."""

    @staticmethod
    def _catalog_product(
        product: Dict[str, Any],
        *,
        confidence: float,
        exact: bool,
        match_type: str,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        normalized = dict(product)
        normalized["brand"] = normalized.get("brand") or normalized.get("brand_name")
        normalized["brand_name"] = normalized.get("brand_name") or normalized.get("brand")
        normalized["confidence_score"] = max(0.0, min(1.0, float(confidence)))
        normalized["is_exact_design_match"] = bool(exact)
        normalized["match_level"] = {
            "exact": "exact",
            "same_design_variant": "variant",
            "catalog_visual_match": "similar",
        }.get(match_type, "similar")
        normalized["match_type"] = match_type
        if reason:
            normalized["rerank_reason"] = reason
        return normalized

    @staticmethod
    def _catalog_recommendation(
        product: Dict[str, Any],
        *,
        score: float,
    ) -> Dict[str, Any]:
        """Normalize a catalog candidate without presenting it as an identified match."""
        normalized = dict(product)
        normalized["brand"] = normalized.get("brand") or normalized.get("brand_name")
        normalized["brand_name"] = normalized.get("brand_name") or normalized.get("brand")
        normalized["similarity_score"] = max(0.0, min(1.0, float(score)))
        normalized["recommendation_reason"] = "Thiết kế tham khảo gần nhất từ catalog Rentzy"
        normalized["match_type"] = None
        normalized["is_exact_design_match"] = False
        return normalized

    def _build_ambiguous_recommendations(self, candidates: List[Any], *, status: str) -> Dict[str, Any]:
        """Keep unverified near-ties as references, never as an identified match."""
        top_score = float(candidates[0].score)
        min_score = float(settings.CATALOG_RETRIEVAL_MIN_SCORE)
        margin = float(settings.CATALOG_RETRIEVAL_AMBIGUOUS_MARGIN)
        recommendations: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        for candidate in candidates:
            score = float(candidate.score)
            if score < min_score or top_score - score > margin:
                break
            product = candidate.product
            product_id = str(product.get("product_id") or "")
            if not product_id or product_id in seen_ids:
                continue
            seen_ids.add(product_id)
            recommendations.append(self._catalog_recommendation(dict(product), score=score))
            if len(recommendations) == 4:
                break
        if len(recommendations) < 2:
            recommendations = []
        logger.warning(
            "  ├── [CatalogRetrieval:RerankUnavailable] Status=%s Top=%.4f Recommendations=%d",
            status,
            top_score,
            len(recommendations),
        )
        reply = "Mình chưa thể xác nhận đúng mẫu trong ảnh với catalog Rentzy lúc này."
        if recommendations:
            reply += " Dưới đây là một vài thiết kế gần nhất để Nàng tham khảo, chưa phải mẫu đã xác minh."
        else:
            reply += " Nàng vui lòng thử lại sau nhé."
        return {
            "is_fashion_image": None,
            "visual_result_type": "no_confident_match",
            "analysis": {"recommendation_products": recommendations},
            "rentzy_product": None,
            "rentzy_products": [],
            "recommendation_products": recommendations,
            "brand_confidence": 0.0,
            "brand_decision_reason": "rerank_unavailable_ambiguous",
            "reply_message": reply,
            "suggested_options": None,
        }

    def analyze_image(
        self,
        image_bytes: bytes,
        user_message: Optional[str] = None,
        image_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run fingerprint, catalog embedding recall, then external fallback."""
        started = time.perf_counter()
        clean_bytes, _mime_type = validate_and_process_image(image_bytes)

        try:
            fingerprint_match = catalog_fingerprint_service.match_image(clean_bytes)
        except Exception as exc:
            logger.warning("[CatalogRetrieval:FingerprintUnavailable] type=%s", type(exc).__name__)
            fingerprint_match = None

        if fingerprint_match:
            fingerprint_exact_bytes = bool(fingerprint_match.exact_bytes)
            fingerprint_strong_match = bool(
                not fingerprint_exact_bytes
                and fingerprint_match.distance
                <= int(settings.CATALOG_FINGERPRINT_EXACT_DISTANCE)
                and fingerprint_match.matched_regions
                >= int(settings.CATALOG_FINGERPRINT_EXACT_MIN_REGIONS)
            )
            fingerprint_exact = fingerprint_exact_bytes or fingerprint_strong_match
            primary = self._catalog_product(
                fingerprint_match.product,
                confidence=1.0,
                exact=fingerprint_exact,
                match_type="exact" if fingerprint_exact else "same_design_variant",
                reason=f"Catalog fingerprint: {fingerprint_match.evidence_source}",
            )
            products = [primary]
            for related in fingerprint_match.related_products:
                related_product = self._catalog_product(
                    related,
                    confidence=1.0,
                    exact=fingerprint_exact,
                    match_type="exact" if fingerprint_exact else "same_design_variant",
                    reason=f"Catalog fingerprint: {fingerprint_match.evidence_source}",
                )
                if related_product.get("product_id") != primary.get("product_id"):
                    products.append(related_product)
            logger.info(
                "  ├── [CatalogRetrieval:Fingerprint] Product=%s Brand=%s Evidence=%s Distance=%s Exact=%s",
                primary.get("product_id"),
                primary.get("brand"),
                fingerprint_match.evidence_source,
                fingerprint_match.distance,
                fingerprint_exact,
            )
            return self._build_catalog_result(
                product=primary,
                products=products,
                confidence=1.0,
                decision_reason=(
                    "catalog_fingerprint_exact"
                    if fingerprint_exact_bytes
                    else "catalog_fingerprint_strong_regional"
                    if fingerprint_strong_match
                    else "catalog_fingerprint_regional"
                ),
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )

        try:
            candidates = catalog_visual_retrieval_service.search(
                clean_bytes,
                top_k=max(5, int(settings.CATALOG_RETRIEVAL_TOP_K)),
            )
        except Exception as exc:
            logger.warning("[CatalogRetrieval:SearchUnavailable] type=%s", type(exc).__name__)
            return self._build_fallback_response(type(exc).__name__)

        if candidates:
            top_score = float(candidates[0].score)
            runner_up = float(candidates[1].score) if len(candidates) > 1 else 0.0
            margin = top_score - runner_up
            if top_score >= float(settings.CATALOG_RETRIEVAL_MIN_SCORE):
                selected = dict(candidates[0].product)
                confidence = top_score
                exact = bool(
                    top_score >= float(settings.CATALOG_RETRIEVAL_EXACT_SCORE)
                    and margin >= float(settings.CATALOG_RETRIEVAL_EXACT_MARGIN)
                )
                reason = (
                    "Embedding catalog có điểm rất cao và tách biệt rõ với ứng viên kế tiếp."
                    if exact
                    else "Ứng viên có điểm embedding cao nhất trong toàn bộ catalog Rentzy."
                )
                decision_reason = (
                    "catalog_embedding_clear_exact"
                    if exact
                    else "catalog_embedding_top1"
                )
                ambiguous = len(candidates) > 1 and margin <= float(
                    settings.CATALOG_RETRIEVAL_AMBIGUOUS_MARGIN
                )

                if ambiguous and settings.CATALOG_RETRIEVAL_VLM_AMBIGUOUS_ONLY:
                    rerank_input = []
                    for candidate in candidates[:5]:
                        item = dict(candidate.product)
                        item["similarity_score"] = candidate.score
                        item["fingerprint_image_url"] = candidate.matched_image_url
                        item["image_urls"] = [candidate.matched_image_url]
                        rerank_input.append(item)
                    reranked = visual_product_reranker.rerank_products(
                        image_bytes=clean_bytes,
                        candidates=rerank_input,
                        user_message=user_message,
                        top_k=min(4, len(rerank_input)),
                    )
                    rerank_status = getattr(reranked, "status", None)
                    if rerank_status is None:
                        rerank_status = (
                            "verified"
                            if reranked and reranked[0].get("rerank_score") is not None
                            else "unusable"
                        )
                    if rerank_status != "verified" or not reranked or reranked[0].get("rerank_score") is None:
                        return self._build_ambiguous_recommendations(candidates, status=rerank_status if rerank_status != "verified" else "unusable")
                    if reranked and reranked[0].get("rerank_score") is not None:
                        selected = dict(reranked[0])
                        confidence = float(selected.get("rerank_score") or 0.0)
                        exact = bool(
                            selected.get("is_exact_design_match")
                            and confidence >= float(settings.CATALOG_RETRIEVAL_VLM_EXACT_MIN_SCORE)
                        )
                        reason = selected.get("rerank_reason") or reason
                        decision_reason = "catalog_embedding_vlm_rerank"
                    logger.info(
                        "  ├── [CatalogRetrieval:Ambiguous] Top=%.4f RunnerUp=%.4f Margin=%.4f Selected=%s",
                        top_score,
                        runner_up,
                        margin,
                        selected.get("product_id"),
                    )

                if exact or confidence >= float(settings.CATALOG_RETRIEVAL_MIN_SCORE):
                    product = self._catalog_product(
                        selected,
                        confidence=confidence,
                        exact=exact,
                        match_type="exact" if exact else "catalog_visual_match",
                        reason=reason,
                    )
                    logger.info(
                        "  ├── [CatalogRetrieval:Accepted] Product=%s Brand=%s Score=%.4f Margin=%.4f Exact=%s Reason=%s",
                        product.get("product_id"),
                        product.get("brand"),
                        confidence,
                        margin,
                        exact,
                        decision_reason,
                    )
                    return self._build_catalog_result(
                        product=product,
                        products=[product],
                        confidence=confidence,
                        decision_reason=decision_reason,
                        elapsed_ms=(time.perf_counter() - started) * 1000.0,
                    )

                logger.info(
                    "  ├── [CatalogRetrieval:RerankBelowThreshold] Score=%.4f Threshold=%.4f",
                    confidence,
                    float(settings.CATALOG_RETRIEVAL_MIN_SCORE),
                )

            logger.info(
                "  ├── [CatalogRetrieval:LowConfidence] Top=%.4f Threshold=%.4f",
                top_score,
                float(settings.CATALOG_RETRIEVAL_MIN_SCORE),
            )

        recommendation_products: List[Dict[str, Any]] = []
        seen_recommendation_ids = set()
        for candidate in candidates[:4]:
            candidate_product = dict(candidate.product)
            product_id = str(candidate_product.get("product_id") or "")
            if not product_id or product_id in seen_recommendation_ids:
                continue
            seen_recommendation_ids.add(product_id)
            recommendation_products.append(
                self._catalog_recommendation(
                    candidate_product,
                    score=float(candidate.score),
                )
            )

        lens_data: Dict[str, Any] = {}
        if settings.GOOGLE_LENS_FALLBACK_ONLY:
            try:
                lens_data = reverse_search_service.search_by_image(
                    clean_bytes,
                    image_url=image_url,
                ) or {}
            except Exception as exc:
                logger.warning("[GoogleLens:FallbackUnavailable] type=%s", type(exc).__name__)

        lens_brand = lens_data.get("brand")
        if is_invalid_brand_name(lens_brand):
            lens_brand = None
        lens_model = lens_data.get("model_name")
        if is_invalid_model_name(lens_model):
            lens_model = None
        analysis = {
            "is_fashion_image": True,
            "visual_result_type": "no_confident_match",
            "brand_or_designer": lens_brand or "Thiết kế may đo / Brand chưa công bố",
            "model_name": lens_model or "Trang phục dạ hội / dự tiệc",
            "is_in_rentzy": False,
            "brand_is_unverified": bool(lens_brand),
            "model_is_unverified": bool(lens_model),
            "brand_verified": False,
            "brand_evidence_source": "google_lens_external_fallback" if lens_brand else "unverified",
            "recommendation_products": recommendation_products,
        }
        logger.info(
            "  └── [CatalogRetrieval:ResultType] Type=no_confident_match Products=0 Recommendations=%d",
            len(recommendation_products),
        )
        return {
            "is_fashion_image": True,
            "visual_result_type": "no_confident_match",
            "analysis": analysis,
            "articles": lens_data.get("articles") or [],
            "rentzy_product": None,
            "rentzy_products": [],
            "recommendation_products": recommendation_products,
            "brand_confidence": float(lens_data.get("brand_confidence") or 0.0),
            "brand_decision_reason": "external_fallback_no_catalog_match",
            "reply_message": self.format_analysis_reply(analysis),
            "suggested_options": None,
        }

    def _build_catalog_result(
        self,
        *,
        product: Dict[str, Any],
        products: List[Dict[str, Any]],
        confidence: float,
        decision_reason: str,
        elapsed_ms: float,
    ) -> Dict[str, Any]:
        visual_result_type = (
            "exact_match"
            if product.get("is_exact_design_match")
            else "similar_match"
        )
        analysis = {
            "is_fashion_image": True,
            "visual_result_type": visual_result_type,
            "brand_or_designer": product.get("brand") or product.get("brand_name"),
            "model_name": product.get("name") or "Sản phẩm Rentzy",
            "category": product.get("category") or "Trang phục",
            "description": product.get("description") or "",
            "is_in_rentzy": True,
            "brand_verified": True,
            "brand_is_unverified": False,
            "model_is_unverified": False,
            "brand_evidence_source": decision_reason,
            "catalog_candidate": product.get("match_type") == "catalog_visual_match",
            "same_design_variant": product.get("match_type") == "same_design_variant",
            "rentzy_product": product,
            "rentzy_products": products,
        }
        articles = [
            {
                "title": item.get("name") or "Sản phẩm Rentzy",
                "url": item["detail_url"],
                "snippet": item.get("brand") or "Rentzy",
            }
            for item in products
            if item.get("detail_url")
        ]
        logger.info(
            "  └── [CatalogRetrieval:Done] Product=%s Confidence=%.4f Time=%.1fms",
            product.get("product_id"),
            confidence,
            elapsed_ms,
        )
        logger.info(
            "  └── [CatalogRetrieval:ResultType] Type=%s Products=%d",
            visual_result_type,
            len(products),
        )
        return {
            "is_fashion_image": True,
            "visual_result_type": visual_result_type,
            "analysis": analysis,
            "articles": articles,
            "rentzy_product": product,
            "rentzy_products": products,
            "brand_confidence": max(0.0, min(1.0, float(confidence))),
            "brand_decision_reason": decision_reason,
            "reply_message": self.format_analysis_reply(analysis, articles=articles),
            "suggested_options": None,
        }

    def format_analysis_reply(
        self,
        analysis: Dict[str, Any],
        articles: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        """Format catalog confidence honestly for the chat UI."""
        if not bool(analysis.get("is_fashion_image", True)):
            description = analysis.get("non_fashion_description") or "hình ảnh không phải trang phục"
            return (
                f"Dạ Nàng ơi! Rentzy nhận thấy ảnh là **{description}**. "
                "Nàng vui lòng gửi ảnh rõ nét có trang phục để Rentzy tìm mẫu nhé."
            )

        raw_brand = analysis.get("brand_or_designer")
        brand = (
            "Thiết kế may đo / Brand chưa công bố"
            if not raw_brand or is_invalid_brand_name(raw_brand)
            else raw_brand
        )
        model_name = analysis.get("model_name") or "Trang phục dạ hội / dự tiệc"
        brand_line = f"• **Thương hiệu:** {brand}"

        if analysis.get("model_is_unverified"):
            model_line = f"• **Tên mẫu gợi ý từ Google Lens:** {model_name} (chưa xác minh với catalog Rentzy)"
        else:
            model_line = f"• **Mẫu thiết kế / BST:** {model_name}"

        visual_result_type = analysis.get("visual_result_type") or (
            "exact_match"
            if (analysis.get("rentzy_product") or {}).get("is_exact_design_match")
            else "similar_match"
            if analysis.get("rentzy_product")
            else "no_confident_match"
        )
        result_heading = {
            "exact_match": "Đã tìm thấy đúng sản phẩm Rentzy",
            "similar_match": "Sản phẩm tương tự tại Rentzy",
            "no_confident_match": "Chưa tìm thấy kết quả đủ tin cậy",
        }[visual_result_type]

        lines = [
            f"**{result_heading}**\n",
            brand_line,
            model_line,
        ]
        product = analysis.get("rentzy_product")
        recommendation_products = analysis.get("recommendation_products") or []
        if not product:
            lines.append("Mình chưa xác nhận được mẫu này trong catalog Rentzy.")
            if recommendation_products:
                lines.append(
                    "• **Gợi ý tham khảo:** Nàng có thể xem thêm một số thiết kế gần nhất trong catalog bên dưới."
                )
        return "\n".join(lines)

    @staticmethod
    def _build_fallback_response(error_msg: str) -> Dict[str, Any]:
        logger.warning("  └── [CatalogRetrieval:ResultUnavailable] Reason=%s", error_msg)
        return {
            "is_fashion_image": True,
            "visual_result_type": None,
            "analysis": {},
            "recommendation_products": [],
            "reply_message": (
                "Dạ Rentzy đã nhận được hình ảnh nhưng hệ thống phân tích thị giác đang bận. "
                "Nàng vui lòng thử lại sau giây lát nhé!"
            ),
            "suggested_options": None,
        }


product_vision_analyzer = ProductVisionAnalyzer()
CatalogVisionAnalyzer = ProductVisionAnalyzer
catalog_vision_analyzer = product_vision_analyzer
