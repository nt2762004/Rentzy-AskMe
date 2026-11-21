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
LATEST_REFERENCE_MARKERS = (
    "mau nay", "cai nay", "chiec nay", "vay nay", "dam nay", "san pham nay",
    "mau vua roi", "mau luc nay", "mau gan nhat", "mau vua gui",
)
LATEST_GROUP_MARKERS = ("vua gui", "vua tim", "vua tra", "gan nhat", "trong anh nay", "trong hinh nay")
VISUAL_TURN_MARKERS = ("lan gui anh", "lan tra anh", "anh thu", "hinh thu")
PREVIOUS_GROUP_MARKERS = (
    "mau truoc", "vay truoc", "dam truoc", "bo truoc", "chiec truoc",
    "anh truoc", "hinh truoc", "lan truoc",
)


def normalize_text(value: Any) -> str:
    raw = unicodedata.normalize("NFD", str(value or "").lower())
    without_marks = "".join(char for char in raw if unicodedata.category(char) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", without_marks).split())


def catalog_size_sub_intent(message: str) -> Optional[str]:
    """Recognize only explicit questions about a displayed item's size.

    This is a narrow factual guard, not a general product-intent classifier.
    Search/filter requests remain with the LLM classifier.
    """
    text = normalize_text(message)
    mentions_size = bool(re.search(r"\bsize\b", text) or re.search(r"\bcỡ\b", message, re.IGNORECASE))
    if not mentions_size:
        return None
    if re.search(r"\b(?:tim|kiem|goi y|loc|cho xem|muon mua|muon thue)\b", text):
        return None
    if not (
        "?" in message
        or re.search(r"\b(?:co|con|gi|nao|bao nhieu|khong|may|vua)\b", text)
    ):
        return None
    wants_price = bool(re.search(r"\b(?:gia|tien|chi phi)\b", text))
    return "product_price_size" if wants_price else "product_size"


def normalize_product(product: Dict[str, Any], *, position: int) -> Dict[str, Any]:
    item = dict(product or {})
    item["result_position"] = int(item.get("result_position") or position)
    item["product_id"] = str(item.get("product_id") or item.get("id") or "")
    item["brand_name"] = item.get("brand_name") or item.get("brand")
    item["brand"] = item.get("brand") or item.get("brand_name")
    item["product_detail_url"] = item.get("product_detail_url") or item.get("detail_url")
    item["detail_url"] = item.get("detail_url") or item.get("product_detail_url")
    return item


def build_product_context(
    products: Sequence[Dict[str, Any]], *, source: str, created_at: str,
    turn_index: Optional[int] = None,
) -> Dict[str, Any]:
    normalized = [
        normalize_product({key: value for key, value in product.items() if key != "result_position"}, position=index)
        for index, product in enumerate(products, start=1)
    ]
    return {
        "source": source,
        "created_at": created_at,
        "turn_index": turn_index,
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
    result = [normalize_product(product, position=index) for index, product in enumerate(products, start=1)]
    for item in result:
        item["context_index"] = len(contexts) - 1
    return result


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
    for match in re.finditer(r"(?:mau|san pham|cai|chiec|vay|dam|anh|hinh|lan gui anh|lan tra anh)\s*(?:so|thu)?\s*(\d+)", message):
        positions.append(int(match.group(1)))
    for phrase, position in ORDINAL_WORDS.items():
        if re.search(rf"\b{re.escape(phrase)}\b", message):
            positions.append(position)
    return list(dict.fromkeys(positions))


def _same_display(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    if a.get("product_id") and a.get("product_id") == b.get("product_id"):
        return True
    return (a.get("context_index"), a.get("result_position")) == (
        b.get("context_index"), b.get("result_position"))


def _ordinal_resolution(
    message: str, contexts: Sequence[Dict[str, Any]], positions: List[int],
) -> ProductReferenceResolution:
    latest = _latest_products(contexts)
    all_products = _all_products(contexts)
    visual_groups = [
        (index, context) for index, context in enumerate(contexts)
        if str(context.get("source") or "").startswith("visual_") and context.get("products")
    ]
    selected: List[Dict[str, Any]] = []
    ambiguous: List[Dict[str, Any]] = []
    explicit_latest = any(marker in message for marker in LATEST_GROUP_MARKERS)
    explicit_visual_turn = any(marker in message for marker in VISUAL_TURN_MARKERS)

    for position in positions:
        index = len(latest) - 1 if position == -1 else position - 1
        candidates: List[Dict[str, Any]] = []
        if explicit_visual_turn:
            turn_index = len(visual_groups) - 1 if position == -1 else position - 1
            if 0 <= turn_index < len(visual_groups):
                group_index, context = visual_groups[turn_index]
                candidates = [
                    {**normalize_product(item, position=offset), "context_index": group_index}
                    for offset, item in enumerate(context["products"], 1)
                ]
        elif explicit_latest:
            if 0 <= index < len(latest):
                candidates = [latest[index]]
        else:
            if 0 <= index < len(latest):
                candidates.append(latest[index])
            # A plain "second model" can also mean the second displayed model
            # across several search turns, or the second image search itself.
            all_index = len(all_products) - 1 if position == -1 else position - 1
            if 0 <= all_index < len(all_products):
                candidates.append(all_products[all_index])
            visual_index = len(visual_groups) - 1 if position == -1 else position - 1
            if 0 <= visual_index < len(visual_groups):
                group_index, context = visual_groups[visual_index]
                if len(context["products"]) == 1:
                    candidates.append({
                        **normalize_product(context["products"][0], position=1),
                        "context_index": group_index,
                    })
        distinct = []
        for candidate in candidates:
            if not any(_same_display(candidate, prior) for prior in distinct):
                distinct.append(candidate)
        if len(distinct) == 1:
            selected.extend(distinct)
        elif distinct:
            ambiguous.extend(distinct)
        else:
            ambiguous.extend(latest or all_products[-3:])

    if ambiguous:
        return ProductReferenceResolution(
            ambiguous_products=tuple(ambiguous), reason="ambiguous_ordinal"
        )
    if selected:
        return ProductReferenceResolution(_unique_products(selected), reason="ordinal")
    return ProductReferenceResolution(reason="unresolved_ordinal")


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
    all_products = _all_products(contexts)
    scored: List[Tuple[int, int, Dict[str, Any]]] = []
    for sequence, product in enumerate(all_products):
        score = 0
        product_id = normalize_text(product.get("product_id"))
        name = normalize_text(product.get("name"))
        brand = normalize_text(product.get("brand_name") or product.get("brand"))
        if product_id and (
            (len(product_id) >= 3 and re.search(rf"\b{re.escape(product_id)}\b", normalized_message))
            or re.search(rf"\b(?:ma|id|code)\s*{re.escape(product_id)}\b", normalized_message)
        ):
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

    if scored and max(item[0] for item in scored) >= 100:
        best_score = max(item[0] for item in scored)
        best = _unique_products(item[2] for item in scored if item[0] == best_score)
        if len(best) == 1:
            return ProductReferenceResolution(best, reason="catalog_identity")
        return ProductReferenceResolution(ambiguous_products=best, reason="ambiguous_catalog_identity")

    positions = _ordinal_positions(normalized_message)
    if positions and contexts:
        return _ordinal_resolution(normalized_message, contexts, positions)

    if any(marker in normalized_message for marker in PREVIOUS_GROUP_MARKERS):
        visual_only = "anh truoc" in normalized_message or "hinh truoc" in normalized_message
        eligible = [
            (index, context) for index, context in enumerate(contexts)
            if context.get("products") and (
                not visual_only or str(context.get("source") or "").startswith("visual_")
            )
        ]
        if eligible:
            group_index, context = eligible[-2] if len(eligible) > 1 else eligible[-1]
            candidates = tuple(
                {**normalize_product(item, position=position), "context_index": group_index}
                for position, item in enumerate(context["products"], 1)
            )
            if len(candidates) == 1:
                return ProductReferenceResolution(candidates, reason="previous_displayed")
            return ProductReferenceResolution(ambiguous_products=candidates, reason="ambiguous_previous")

    if scored:
        best_score = max(item[0] for item in scored)
        best = _unique_products(item[2] for item in scored if item[0] == best_score)
        if len(best) == 1:
            return ProductReferenceResolution(best, reason="catalog_identity")
        return ProductReferenceResolution(ambiguous_products=best, reason="ambiguous_catalog_identity")

    if any(marker in normalized_message for marker in LATEST_REFERENCE_MARKERS):
        if len(latest) == 1:
            return ProductReferenceResolution((latest[0],), reason="latest_displayed")
        if latest:
            return ProductReferenceResolution(ambiguous_products=tuple(latest), reason="ambiguous_latest")

    if focused_product and any(marker in normalized_message for marker in FOCUSED_REFERENCE_MARKERS):
        return ProductReferenceResolution((dict(focused_product),), reason="focused_reference")

    if any(marker in normalized_message for marker in FOCUSED_REFERENCE_MARKERS):
        if len(latest) == 1:
            return ProductReferenceResolution((latest[0],), reason="latest_displayed")
        if latest:
            return ProductReferenceResolution(ambiguous_products=tuple(latest), reason="ambiguous_latest")

    return ProductReferenceResolution()
