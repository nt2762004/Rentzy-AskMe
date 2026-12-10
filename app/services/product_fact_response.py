"""Select product facts from catalog and the cards displayed in this session."""

from __future__ import annotations

from datetime import datetime
from html import unescape
import re
from typing import Any, Dict, List, Optional, Sequence


def _price(value: Any) -> Optional[int]:
    try:
        result = int(value)
        return result if result > 0 else None
    except (TypeError, ValueError):
        return None


def _sizes(value: Any) -> List[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip().upper().replace(" ", "") for item in value if str(item).strip()]


def _display_time(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return None


def _duration_days(value: Any) -> Optional[int]:
    """Accept only an explicit, positive rental period supplied by a source."""
    if isinstance(value, bool):
        return None
    try:
        days = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return days if 1 <= days <= 365 and str(value).strip() == str(days) else None


def _availability_status(source: Dict[str, Any]) -> Optional[str]:
    raw_status = source.get("availability_status")
    if raw_status in {"available", "coming_soon"}:
        return raw_status
    raw_coming = source.get("is_coming")
    if isinstance(raw_coming, bool):
        return "coming_soon" if raw_coming else "available"
    return None


def _text(value: Any, *, limit: int = 1200) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = unescape(re.sub(r"<[^>]+>", " ", value))
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit] if cleaned else None


def build_product_facts(
    products: Sequence[Dict[str, Any]], details: Dict[str, Optional[Dict[str, Any]]],
    fields: Sequence[str],
) -> List[Dict[str, Any]]:
    """Keep only requested business facts, with their source and display time."""
    facts = []
    for product in products:
        product_id = str(product.get("product_id") or "")
        detail = details.get(product_id) or {}
        row: Dict[str, Any] = {
            "product_id": product_id,
            "name": str(product.get("name") or detail.get("name") or "mẫu Nàng chọn"),
            "fields": list(fields),
            "displayed_at": _display_time(product.get("displayed_at")),
        }
        current_availability = _availability_status(detail)
        displayed_availability = _availability_status(product)
        if current_availability is not None or "availability" in fields:
            row["availability_current"] = current_availability
        if displayed_availability is not None or "availability" in fields:
            row["availability_displayed"] = displayed_availability
        if "brand" in fields:
            row["brand"] = _text(detail.get("brand_name") or detail.get("brand") or product.get("brand_name") or product.get("brand"), limit=160)
        if "category" in fields:
            row["category"] = _text(detail.get("category") or product.get("category"), limit=160)
        if "description" in fields:
            row["description"] = _text(detail.get("description") or product.get("description"))
        if "detail_url" in fields:
            row["detail_url"] = _text(
                detail.get("product_detail_url") or detail.get("detail_url")
                or product.get("product_detail_url") or product.get("detail_url"),
                limit=500,
            )
        if "price" in fields:
            row["price_current"] = _price(detail.get("rental_price"))
            row["price_displayed"] = _price(product.get("rental_price"))
        if "size" in fields:
            row["sizes_current"] = _sizes(detail.get("available_sizes"))
            row["sizes_displayed"] = _sizes(product.get("available_sizes"))
        if "rental_duration" in fields:
            current_days = _duration_days(detail.get("rental_duration_days"))
            displayed_days = _duration_days(product.get("rental_duration_days"))
            row["rental_duration_current"] = f"{current_days} ngày" if current_days else None
            row["rental_duration_displayed"] = f"{displayed_days} ngày" if displayed_days else None
            row["duration_status"] = "verified" if current_days or displayed_days else "not_provided_by_catalog_or_card"
            row["rental_price_reference"] = _price(detail.get("rental_price")) or _price(product.get("rental_price"))
        facts.append(row)
    return facts
