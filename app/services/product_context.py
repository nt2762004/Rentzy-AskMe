"""Resolve product references against products already shown in one chat session."""

from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


GENERIC_PRODUCT_WORDS = {
    "ao", "bo", "cai", "chiec", "dam", "do", "mau", "san", "pham", "set",
    "trang", "phuc", "vay", "va", "the", "thu", "này", "nay", "do",
}

ORDINAL_WORDS = {
    "dau tien": 1,
    "thu nhat": 1,
    "thu hai": 2,
    "thu ba": 3,
    "thu tu": 4,
    "thu nam": 5,
    "cuoi cung": -1,
}

FOCUSED_REFERENCE_MARKERS = (
    "mau nay", "mau do", "cai nay", "cai do", "chiec nay", "chiec do",
    "vay nay", "vay do", "dam nay", "dam do", "san pham nay", "san pham do",
    "mau vua roi", "mau luc nay", "mau gan nhat",
)


def normalize_text(value: Any) -> str:
    raw = unicodedata.normalize("NFD", str(value or "").lower())
    without_marks = "".join(char for char in raw if unicodedata.category(char) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", without_marks).split())


def normalize_product(product: Dict[str, Any], *, position: int) -> Dict[str, Any]:
    item = dict(product or {})
    item["result_position"] = int(position)
    item["product_id"] = str(item.get("product_id") or item.get("id") or "")
    item["brand_name"] = item.get("brand_name") or item.get("brand")
    item["brand"] = item.get("brand") or item.get("brand_name")
    item["product_detail_url"] = item.get("product_detail_url") or item.get("detail_url")
    item["detail_url"] = item.get("detail_url") or item.get("product_detail_url")
    return item


def build_product_context(products: Sequence[Dict[str, Any]], *, source: str, created_at: str) -> Dict[str, Any]:
    normalized = [normalize_product(product, position=index) for index, product in enumerate(products, start=1)]
    return {
        "source": source,
        "created_at": created_at,
        "products": normalized,
    }


@dataclass(frozen=True)
class ProductReferenceResolution:
    referenced_products: Tuple[Dict[str, Any], ...] = ()
    ambiguous_products: Tuple[Dict[str, Any], ...] = ()
    reason: str = "no_reference"


def _all_products(contexts: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    flattened: List[Dict[str, Any]] = []
    for group_index, context in enumerate(contexts):
        for position, product in enumerate(context.get("products") or [], start=1):
            item = normalize_product(product, position=int(product.get("result_position") or position))
            item["context_index"] = group_index
            flattened.append(item)
    return flattened


def _latest_products(contexts: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not contexts:
        return []
    products = contexts[-1].get("products") or []
    return [normalize_product(product, position=index) for index, product in enumerate(products, start=1)]


def _unique_products(products: Iterable[Dict[str, Any]]) -> Tuple[Dict[str, Any], ...]:
    result: List[Dict[str, Any]] = []
    seen = set()
    for product in products:
        identity = str(product.get("product_id") or product.get("name") or id(product))
        if identity in seen:
            continue
        seen.add(identity)
        result.append(product)
    return tuple(result)


def _ordinal_positions(message: str) -> List[int]:
    positions: List[int] = []
    for match in re.finditer(r"(?:mau|san pham|cai|chiec|vay|dam)\s*(?:so|thu)?\s*(\d+)", message):
        positions.append(int(match.group(1)))
    for phrase, position in ORDINAL_WORDS.items():
        if phrase in message:
            positions.append(position)
    return list(dict.fromkeys(positions))


def resolve_product_references(
    message: str,
    contexts: Sequence[Dict[str, Any]],
    focused_product: Optional[Dict[str, Any]] = None,
) -> ProductReferenceResolution:
    """Resolve only products already present in the session; never invent catalog entities."""
    normalized_message = normalize_text(message)
    if not normalized_message:
        return ProductReferenceResolution()

    latest = _latest_products(contexts)
    positions = _ordinal_positions(normalized_message)
    if positions and latest:
        selected = []
        for position in positions:
            index = len(latest) - 1 if position == -1 else position - 1
            if 0 <= index < len(latest):
                selected.append(latest[index])
        if selected:
            return ProductReferenceResolution(_unique_products(selected), reason="ordinal")

    all_products = _all_products(contexts)
    scored: List[Tuple[int, int, Dict[str, Any]]] = []
    for sequence, product in enumerate(all_products):
        score = 0
        product_id = normalize_text(product.get("product_id"))
        name = normalize_text(product.get("name"))
        brand = normalize_text(product.get("brand_name") or product.get("brand"))
        if product_id and product_id in normalized_message:
            score += 120
        if name and len(name) >= 4 and name in normalized_message:
            score += 100
        model_codes = {
            token for token in name.split()
            if len(token) >= 3 and any(char.isdigit() for char in token)
        }
        if any(code in normalized_message for code in model_codes):
            score += 120
        name_tokens = {
            token for token in name.split()
            if len(token) >= 4 and token not in GENERIC_PRODUCT_WORDS
        }
        score += 15 * sum(1 for token in name_tokens if token in normalized_message)
        if brand and len(brand) >= 3 and brand in normalized_message:
            score += 20
        if score:
            scored.append((score, sequence, product))

    if scored:
        best_score = max(item[0] for item in scored)
        best = _unique_products(item[2] for item in scored if item[0] == best_score)
        if len(best) == 1 or best_score >= 100:
            return ProductReferenceResolution(best, reason="catalog_identity")
        return ProductReferenceResolution(ambiguous_products=best, reason="ambiguous_catalog_identity")

    if focused_product and any(marker in normalized_message for marker in FOCUSED_REFERENCE_MARKERS):
        return ProductReferenceResolution((dict(focused_product),), reason="focused_reference")

    return ProductReferenceResolution()
