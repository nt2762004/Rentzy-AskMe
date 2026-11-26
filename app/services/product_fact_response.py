"""Select product facts from catalog and the cards displayed in this session."""

from __future__ import annotations

from datetime import datetime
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
