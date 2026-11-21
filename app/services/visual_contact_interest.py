"""Ground a visual-search consultation request to a displayed product."""

from __future__ import annotations

import re
import logging
from typing import Any, Optional

from app.services.product_context import normalize_text, resolve_product_references

logger = logging.getLogger(__name__)


def _reject(session: Any, reason: str) -> None:
    logger.info("[VisualContact:Rejected] Session=%s Reason=%s", session.session_id, reason)
    return None


_TEMPORAL_REFERENCES = ("truoc do", "luc truoc", "luc nay", "vua roi", "ban nay")
_INTEREST_SIGNALS = (
    "quan tam", "thich", "ung", "muon thue", "muon lay", "muon dat",
    "tu van", "can tu van", "nho tu van", "muon duoc tu van",
)
_DETAIL_REQUESTS = (
    "gia", "bao nhieu", "size", "kich thuoc", "chat lieu", "mau sac",
    "chi tiet", "thong tin", "tinh trang", "con khong", "con hang",
    "dat coc", "phi", "chinh sach", "xem them", "cho xem",
)


def is_product_detail_request(message: str) -> bool:
    normalized = normalize_text(message.replace("đ", "d").replace("Đ", "D"))
    return any(re.search(rf"\b{re.escape(term)}\b", normalized) for term in _DETAIL_REQUESTS)


def is_standalone_interest(message: str) -> bool:
    normalized = normalize_text(message.replace("đ", "d").replace("Đ", "D"))
    return (any(re.search(rf"\b{re.escape(signal)}\b", normalized) for signal in _INTEREST_SIGNALS)
            and not is_product_detail_request(message))


def visual_interest_product(session: Any, message: str, *, intent_confirmed: bool = False) -> Optional[dict[str, Any]]:
    """Return one grounded visual result for a standalone consultation intent.

    The classifier decides intent; this function independently enforces product
    provenance and rejects messages that ask for information at the same time.
    Whether to offer a contact form depends on the separately verified profile.
    """
    if not session.visual_searches:
        return _reject(session, "no_visual_search")

    normalized = normalize_text(message.replace("đ", "d").replace("Đ", "D"))
    # The LLM identifies intent. A narrow negative guard prevents a contact
    # action from swallowing an explicit product-detail question.
    if is_product_detail_request(message):
        return _reject(session, "product_detail_request")
    if not intent_confirmed and not is_standalone_interest(message):
        return _reject(session, "intent_not_confirmed")

    visual_contexts = [
        context for context in session.product_contexts
        if context.get("source") in {"visual_search", "visual_recommendation"}
        and context.get("products")
    ]
    if not visual_contexts:
        return _reject(session, "no_visual_context")

    recorded_ids = {
        str(product.get("product_id") or "")
        for search in session.visual_searches
        for group in ("products", "recommendations")
        for product in search.get(group) or []
        if product.get("product_id")
    }
    if not recorded_ids:
        return _reject(session, "no_recorded_product_ids")
    visual_contexts = [
        {**context, "products": [
            product for product in context.get("products") or []
            if str(product.get("product_id") or product.get("id") or "") in recorded_ids
        ]}
        for context in visual_contexts
    ]
    visual_contexts = [context for context in visual_contexts if context["products"]]
    if not visual_contexts:
        return _reject(session, "context_ids_not_recorded")

    latest_products = visual_contexts[-1].get("products") or []
    has_explicit_identity = any(
        (len(normalize_text(product.get("product_id"))) >= 3
         and normalize_text(product.get("product_id")) in normalized)
        or (len(normalize_text(product.get("name"))) >= 4
            and normalize_text(product.get("name")) in normalized)
        for context in visual_contexts for product in context.get("products") or []
    )
    if len(latest_products) > 1 and not has_explicit_identity and any(
        marker in normalized for marker in _TEMPORAL_REFERENCES
    ):
        return _reject(session, "ambiguous_latest_visual_group")

    visual_ids = recorded_ids
    focus = session.focused_product
    if not focus or str(focus.get("product_id") or focus.get("id") or "") not in visual_ids:
        focus = None

    resolution = resolve_product_references(message, visual_contexts, focus)
    if resolution.ambiguous_products or len(resolution.referenced_products) != 1:
        # "the previous dress" is safe only when the latest visual search
        # showed precisely one candidate; never guess among several dresses.
        if resolution.ambiguous_products or resolution.referenced_products:
            return _reject(session, "ambiguous_reference")
        latest = visual_contexts[-1].get("products") or []
        if len(latest) != 1:
            return _reject(session, "multiple_visual_products")
        # A short "tư vấn đi" immediately after a single visual result refers
        # to that result, but never guess if a later product search intervened.
        if not any(marker in normalized for marker in _TEMPORAL_REFERENCES):
            if not session.product_contexts or session.product_contexts[-1].get("source") not in {
                "visual_search", "visual_recommendation",
            }:
                return _reject(session, "newer_product_context")
        product = latest[0]
    else:
        product = resolution.referenced_products[0]

    product_id = str(product.get("product_id") or product.get("id") or "")
    if not product_id or product_id not in visual_ids:
        return _reject(session, "product_not_in_visual_search")
    logger.info("[VisualContact:Resolved] Session=%s Product=%s", session.session_id, product_id)
    return product
