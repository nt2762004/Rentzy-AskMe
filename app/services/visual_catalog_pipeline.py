"""High-level visual catalog pipeline hidden behind one internal tool."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional

from app.agents.product.tools import find_rentzy_products
from app.agents.product.vision import product_vision_analyzer
from app.services.rentzy_catalog import rentzy_catalog_service

logger = logging.getLogger(__name__)


def _score(value: Any) -> float:
    raw = float(value or 0.0)
    return max(0.0, min(1.0, raw / 100.0 if raw > 1.0 else raw))


def _catalog_card(item: Dict[str, Any], analysis: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "product_id": str(item.get("product_id")),
        "name": item.get("name") or analysis.get("model_name") or "Sản phẩm Rentzy",
        "brand_name": item.get("brand") or item.get("brand_name"),
        "category": item.get("category") or analysis.get("category") or "Trang phục",
        "color": item.get("color") or analysis.get("main_color"),
        "rental_price": int(item.get("rental_price") or 0),
        "brand_price": item.get("original_price") or item.get("sale_price"),
        "available_sizes": list(item.get("available_sizes") or []),
        "primary_image_url": item.get("primary_image_url"),
        "product_detail_url": item.get("detail_url") or item.get("product_detail_url"),
        "status": "active",
        "description": item.get("description") or "",
        "similarity_score": _score(item.get("similarity_score") or item.get("confidence_score")),
        "rerank_reason": item.get("rerank_reason"),
        "match_type": item.get("match_type") or (
            "exact" if item.get("is_exact_design_match") else "catalog_visual_match"
        ),
        "is_coming": None,
        "availability_status": None,
    }


def _recommendation_query(analysis: Dict[str, Any]) -> str:
    placeholders = {"", "trang phục", "trang phục dạ hội / dự tiệc"}
    terms: list[str] = []
    for key in ("category", "main_color", "material", "silhouette", "model_name"):
        value = str(analysis.get(key) or "").strip()
        if value.lower() not in placeholders and value not in terms:
            terms.append(value)
    return " ".join(terms) or "đầm váy thời trang"


def _extract_availability(source: Dict[str, Any]) -> tuple[Optional[bool], Optional[str]]:
    raw_coming = source.get("is_coming")
    raw_status = source.get("availability_status")
    if isinstance(raw_coming, bool):
        return raw_coming, ("coming_soon" if raw_coming else "available")
    if raw_status in {"available", "coming_soon"}:
        return (raw_status == "coming_soon"), raw_status
    return None, None


def hydrate_product_cards(
    *groups: list[Dict[str, Any]],
    fetch_detail: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None,
) -> None:
    """Hydrate authoritative sizes, media URLs, and availability for displayed cards."""

    cards = [card for group in groups for card in group]
    for card in cards:
        # Sizes and availability from vision/candidate metadata are not authoritative inventory.
        card["available_sizes"] = []
        card["is_coming"] = None
        card["availability_status"] = None

    ids = list(dict.fromkeys(str(card.get("product_id") or "") for card in cards))
    ids = [product_id for product_id in ids if product_id.isdecimal()]
    if not ids:
        return

    loader = fetch_detail or rentzy_catalog_service.get_product_by_id

    def _safe_fetch(product_id: str) -> Optional[Dict[str, Any]]:
        try:
            detail = loader(int(product_id))
            return detail if isinstance(detail, dict) and str(detail.get("product_id") or "") == product_id else None
        except Exception as exc:
            logger.warning("[VisualCatalogPipeline] hydrate_error_type=%s", type(exc).__name__)
            return None

    with ThreadPoolExecutor(max_workers=min(4, len(ids))) as executor:
        details = dict(zip(ids, executor.map(_safe_fetch, ids)))

    for card in cards:
        detail = details.get(str(card.get("product_id") or ""))
        if not detail:
            continue
        card["available_sizes"] = list(detail.get("available_sizes") or [])
        card["primary_image_url"] = card.get("primary_image_url") or detail.get("primary_image_url")
        card["product_detail_url"] = (
            card.get("product_detail_url") or detail.get("product_detail_url") or detail.get("detail_url")
        )
        is_coming, availability_status = _extract_availability(detail)
        card["is_coming"] = is_coming
        card["availability_status"] = availability_status


def _hydrate_cards(*groups: list[Dict[str, Any]]) -> None:
    """Hydrate only candidates already selected by backend visual retrieval."""
    hydrate_product_cards(*groups)


def run_visual_catalog_pipeline(
    *,
    image_bytes: bytes,
    message: str,
    constraints: Dict[str, Any],
    limit: int,
) -> Dict[str, Any]:
    vision = product_vision_analyzer.analyze_image(
        image_bytes=image_bytes,
        user_message=message,
    )
    analysis = vision.get("analysis") or {}
    result_type = vision.get("visual_result_type")
    issue = vision.get("visual_search_issue")
    is_fashion_image = vision.get("is_fashion_image")
    matched = (
        vision.get("rentzy_products")
        or analysis.get("rentzy_products")
        or ([vision.get("rentzy_product") or analysis.get("rentzy_product")]
            if vision.get("rentzy_product") or analysis.get("rentzy_product") else [])
    )
    products: list[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in matched[:limit]:
        product_id = str((item or {}).get("product_id") or "")
        if not product_id or product_id in seen:
            continue
        seen.add(product_id)
        products.append(_catalog_card(item, analysis))

    if result_type is None and products:
        result_type = "exact_match" if products[0].get("match_type") == "exact" else "similar_match"

    recommendations: list[Dict[str, Any]] = []
    if result_type == "no_confident_match":
        products = []
        raw = vision.get("recommendation_products") or analysis.get("recommendation_products") or []
        if not raw and not issue and is_fashion_image is not False:
            raw = find_rentzy_products(
                _recommendation_query(analysis),
                min_price=constraints.get("min_price"),
                max_price=constraints.get("max_price"),
                size=constraints.get("size"),
                color=constraints.get("color"),
                category=constraints.get("category"),
                limit=limit,
            )
        seen.clear()
        for item in raw[:limit]:
            product_id = str((item or {}).get("product_id") or "")
            if not product_id or product_id in seen:
                continue
            seen.add(product_id)
            card = _catalog_card(item, analysis)
            card["match_type"] = None
            card["recommendation_reason"] = item.get("recommendation_reason") or "Gợi ý từ catalog Rentzy"
            recommendations.append(card)

    _hydrate_cards(products, recommendations)
    return {
        "visual_result_type": result_type or "no_confident_match",
        "visual_search_issue": issue,
        "is_fashion_image": is_fashion_image,
        "products": products,
        "recommendation_products": recommendations,
        "provider": "catalog_visual_pipeline",
    }
