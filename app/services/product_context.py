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
    "dau": 1,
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
    raw = unicodedata.normalize("NFD", str(value or "").lower().replace("đ", "d"))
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


def catalog_price_sub_intent(message: str) -> Optional[str]:
    """Recognize a direct rental-price fact question, excluding price filters."""
    text = normalize_text(message)
    if catalog_rental_duration_sub_intent(message):
        return None
    if not re.search(r"\b(?:gia|tien|chi phi)\b", text):
        return None
    if re.search(r"\b(?:tim|kiem|goi y|loc|duoi|tren|khoang|ngan sach|toi da)\b", text):
        return None
    if re.search(r"\b(?:bao nhieu|nhieu|nao|gi|may|vua)\b", text) or re.search(
        r"\b(?:gia|tien|chi phi)\s+(?:thue\s+)?\d+\s+(?:mau|san pham|vay|dam)\b", text
    ):
        return "product_price"
    return None


def catalog_rental_duration_sub_intent(message: str) -> Optional[str]:
    """Distinguish a displayed price's rental period from its amount."""
    text = normalize_text(message)
    if re.search(r"\b(?:tim|kiem|goi y|loc)\b", text):
        return None
    asks_period = bool(
        re.search(r"\b(?:bao nhieu|may)\s+(?:ngay|dem|tieng|gio|thang|tuan)\b", text)
        or re.search(r"\bbao lau\b|\bthoi (?:gian|han) thue\b|\bky han thue\b", text)
        or re.search(r"\b(?:ngay|dem)\s+(?:thue|su dung)\b", text)
    )
    refers_to_item_or_price = bool(re.search(
        r"\b(?:gia|mau|san pham|vay|dam|ao|bo|cai|chiec|do)\b", text,
    ))
    return "product_rental_duration" if asks_period and refers_to_item_or_price else None


def catalog_overview_sub_intent(message: str) -> Optional[str]:
    """Recognize a request for verified details about an already displayed item."""
    text = normalize_text(message)
    if re.search(r"\b(?:tim|kiem|goi y|loc|cho xem|muon mua|muon thue)\b", text):
        return None
    refers_to_item = bool(re.search(
        r"\b(?:mau|san pham|vay|dam|ao|bo|cai|chiec)\b", text,
    ))
    asks_overview = bool(
        re.search(r"\b(?:thong tin|chi tiet|gioi thieu|mo ta)\b", text)
        or re.search(r"\b(?:nhu the nao|the nao|ra sao|nhu nao)\b", text)
    )
    return "product_overview" if refers_to_item and asks_overview else None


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
    turn_index: Optional[int] = None, user_turn: Optional[int] = None,
) -> Dict[str, Any]:
    normalized = [
        normalize_product({key: value for key, value in product.items() if key != "result_position"}, position=index)
        for index, product in enumerate(products, start=1)
    ]
    return {
        "source": source,
        "created_at": created_at,
        "turn_index": turn_index,
        "user_turn": user_turn,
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
            item["displayed_at"] = context.get("created_at")
            flattened.append(item)
    return flattened


def _latest_products(contexts: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not contexts:
        return []
    products = contexts[-1].get("products") or []
    result = [normalize_product(product, position=index) for index, product in enumerate(products, start=1)]
    for item in result:
        item["context_index"] = len(contexts) - 1
        item["displayed_at"] = contexts[-1].get("created_at")
    return result


def _unique_products(products: Iterable[Dict[str, Any]]) -> Tuple[Dict[str, Any], ...]:
    result: List[Dict[str, Any]] = []
    seen = set()
    for product in products:
        identity = (product.get("context_index"), product.get("result_position"))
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
        if re.search(rf"\b{re.escape(phrase)}\b", message):
            positions.append(position)
    return list(dict.fromkeys(positions))


def requested_product_count(message: str) -> Optional[int]:
    """A count such as 'giá 2 mẫu' is distinct from 'mẫu thứ 2'."""
    match = re.search(r"\b(\d+)\s+(?:mau|san pham|vay|dam)\b", normalize_text(message))
    return int(match.group(1)) if match else None


def is_product_history_request(message: str) -> bool:
    text = normalize_text(message)
    return bool(
        re.search(r"\b(?:cac|nhung)\s+(?:mau|san pham|vay|dam)\b", text)
        and re.search(r"\b(?:vua|da)\s+(?:tra|tim|xem|gui)\b", text)
    )


def is_product_image_request(message: str) -> bool:
    """Recognize a request to see a previously displayed product's photo."""
    text = normalize_text(message)
    if not re.search(r"\b(?:anh|hinh|photo)\b", text):
        return False
    if re.search(r"\b(?:tim|kiem|tra)\b.*\b(?:bang|qua|tu)\s+(?:anh|hinh)\b", text):
        return False
    asks_to_show = bool(re.search(r"\b(?:xem|hien|show)\b", text) or "gui lai" in text)
    product_reference = bool(re.search(
        r"\b(?:mau|san pham|vay|dam|ao|bo|cai|chiec|do|nay)\b", text,
    ))
    return asks_to_show and product_reference


def _same_display(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return (a.get("context_index"), a.get("result_position")) == (
        b.get("context_index"), b.get("result_position"))


def _visual_turn_number(message: str) -> Optional[int]:
    match = re.search(r"\b(?:anh|hinh|lan gui anh|lan tra anh)\s*(?:so|thu)?\s*(\d+)\b", message)
    if match:
        return int(match.group(1))
    for phrase, position in ORDINAL_WORDS.items():
        if re.search(rf"\b(?:anh|hinh|lan gui anh|lan tra anh)\s+{re.escape(phrase)}\b", message):
            return position
    return None


def _ordinal_resolution(
    message: str, contexts: Sequence[Dict[str, Any]], positions: List[int],
) -> ProductReferenceResolution:
    all_products = _all_products(contexts)
    visual_groups = [
        (index, context) for index, context in enumerate(contexts)
        if str(context.get("source") or "").startswith("visual_") and context.get("products")
    ]
    selected: List[Dict[str, Any]] = []
    explicit_latest = any(marker in message for marker in LATEST_GROUP_MARKERS)
    visual_turn = _visual_turn_number(message)
    if visual_turn is not None:
        turn_index = len(visual_groups) - 1 if visual_turn == -1 else visual_turn - 1
        if not 0 <= turn_index < len(visual_groups):
            return ProductReferenceResolution(reason="unresolved_ordinal")
        group_index, context = visual_groups[turn_index]
        scope = [
            {**normalize_product(item, position=offset), "context_index": group_index}
            for offset, item in enumerate(context["products"], 1)
        ]
    elif explicit_latest:
        scope = _latest_products(contexts)
    else:
        scope = all_products

    for position in positions:
        index = len(scope) - 1 if position == -1 else position - 1
        if not 0 <= index < len(scope):
            return ProductReferenceResolution(reason="unresolved_ordinal")
        selected.append(scope[index])
    if selected:
        return ProductReferenceResolution(_unique_products(selected), reason="ordinal")
    return ProductReferenceResolution(reason="unresolved_ordinal")


def resolve_product_references(
    message: str,
    contexts: Sequence[Dict[str, Any]],
    focused_product: Optional[Dict[str, Any]] = None,
    *,
    product_request_events: Sequence[Dict[str, Any]] = (),
) -> ProductReferenceResolution:
    """Resolve only products already present in the session; never invent catalog entities."""
    normalized_message = normalize_text(message)
    if not normalized_message:
        return ProductReferenceResolution()

    latest = _latest_products(contexts)
    all_products = _all_products(contexts)
    # Multiple explicit identifiers in one question are a comparison, not an
    # ambiguous single reference. Every identifier must map to one displayed ID.
    explicit_hits: Dict[str, List[Dict[str, Any]]] = {}
    for product in all_products:
        identifiers = {normalize_text(product.get("product_id"))}
        identifiers.update(
            token for token in normalize_text(product.get("name")).split()
            if len(token) >= 3 and any(char.isdigit() for char in token)
        )
        for identifier in identifiers:
            if identifier and re.search(rf"\b{re.escape(identifier)}\b", normalized_message):
                explicit_hits.setdefault(identifier, []).append(product)
    if len(explicit_hits) > 1:
        ordered_hits = sorted(explicit_hits.items(), key=lambda item: normalized_message.find(item[0]))
        selected = []
        for _, matches in ordered_hits:
            unique = _unique_products(matches)
            if len(unique) != 1:
                selected = []
                break
            selected.append(unique[0])
        selected = list(_unique_products(selected))
        if len(selected) > 1:
            return ProductReferenceResolution(tuple(selected), reason="multiple_catalog_identities")
    recent_event_products: Tuple[Dict[str, Any], ...] = ()
    if product_request_events and contexts:
        recent_event = next((item for item in reversed(product_request_events)
                             if isinstance(item, dict) and item.get("products")), None)
        latest_turn = contexts[-1].get("user_turn")
        event_turn = recent_event.get("user_turn") if recent_event else None
        event_context_count = recent_event.get("context_count") if recent_event else None
        event_is_current = (
            event_context_count >= len(contexts)
            if type(event_context_count) is int
            else type(latest_turn) is int and type(event_turn) is int and event_turn >= latest_turn
        )
        if event_is_current:
            ids = [str(item.get("product_id") or "") for item in recent_event["products"]
                   if isinstance(item, dict)]
            recent_event_products = _unique_products(
                product for product_id in ids
                for product in reversed(all_products)
                if str(product.get("product_id")) == product_id
            )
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

    # A customer can refer to a displayed model by a shortened code, with or
    # without saying "mã". Never resolve a prefix shared by different models.
    code_hint = re.search(r"\b(?:ma|code|id)\s+(?:la\s+)?([a-z0-9]{3,})\b", normalized_message)
    informal_hints = re.findall(
        r"\b(?:mau|vay|dam|san pham)\s+([a-z0-9]{3,})\b", normalized_message
    )
    # Bare code stems such as "lavie kia" are useful too, but require the
    # complete alphabetic stem to avoid matching ordinary short words.
    message_tokens = set(normalized_message.split())
    hints = {code_hint.group(1)} if code_hint else set(informal_hints)
    matches_by_id: Dict[str, Dict[str, Any]] = {}
    for product in all_products:
        codes = [token for token in normalize_text(product.get("name")).split()
                 if re.fullmatch(r"[a-z]+[a-z0-9]*\d+[a-z0-9]*", token)]
        for code in codes:
            stem = re.match(r"[a-z]+", code).group()
            if (any(code.startswith(hint) for hint in hints if hint not in GENERIC_PRODUCT_WORDS)
                    or (len(stem) >= 4 and stem in message_tokens)):
                matches_by_id[str(product.get("product_id"))] = product
                break
    if matches_by_id:
        matches = tuple(matches_by_id.values())
        if len(matches) == 1:
            return ProductReferenceResolution(matches, reason="catalog_code_prefix")
        return ProductReferenceResolution(ambiguous_products=matches, reason="ambiguous_code_prefix")
    if code_hint:
        return ProductReferenceResolution(reason="unresolved_code_prefix")

    positions = _ordinal_positions(normalized_message)
    if positions and contexts:
        return _ordinal_resolution(normalized_message, contexts, positions)

    visual_turn = _visual_turn_number(normalized_message)
    if visual_turn is not None:
        visual_groups = [
            (index, context) for index, context in enumerate(contexts)
            if str(context.get("source") or "").startswith("visual_") and context.get("products")
        ]
        index = len(visual_groups) - 1 if visual_turn == -1 else visual_turn - 1
        if not 0 <= index < len(visual_groups):
            return ProductReferenceResolution(reason="unresolved_visual_turn")
        group_index, context = visual_groups[index]
        candidates = tuple(
            {**normalize_product(item, position=position), "context_index": group_index}
            for position, item in enumerate(context["products"], 1)
        )
        if len(candidates) == 1:
            return ProductReferenceResolution(candidates, reason="visual_turn")
        return ProductReferenceResolution(ambiguous_products=candidates, reason="ambiguous_visual_turn")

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
        if len(recent_event_products) == 1:
            return ProductReferenceResolution(recent_event_products, reason="recent_request_event")
        if recent_event_products:
            return ProductReferenceResolution(ambiguous_products=recent_event_products, reason="ambiguous_recent_request")
        if len(latest) == 1:
            return ProductReferenceResolution((latest[0],), reason="latest_displayed")
        if latest:
            return ProductReferenceResolution(ambiguous_products=tuple(latest), reason="ambiguous_latest")

    if any(marker in normalized_message for marker in FOCUSED_REFERENCE_MARKERS):
        if len(recent_event_products) == 1:
            return ProductReferenceResolution(recent_event_products, reason="recent_request_event")
        if recent_event_products:
            return ProductReferenceResolution(ambiguous_products=recent_event_products, reason="ambiguous_recent_request")
        if len(latest) == 1:
            return ProductReferenceResolution((latest[0],), reason="latest_displayed")
        if latest:
            return ProductReferenceResolution(ambiguous_products=tuple(latest), reason="ambiguous_latest")

    return ProductReferenceResolution()
