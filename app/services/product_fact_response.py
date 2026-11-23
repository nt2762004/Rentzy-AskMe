"""Ground natural product fact replies in catalog and displayed session facts."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

from google.genai import types

from app.services.product_context import normalize_text

logger = logging.getLogger(__name__)

_PRICE_RE = re.compile(r"(?<!\w)(\d[\d., ]*)\s*(?:đ|vnd)\b", re.IGNORECASE)
_SIZE_RE = re.compile(
    r"(?<!\w)(?:FREESIZE|FREE\s+SIZE|3XL|2XL|XXL|XL|XS|S\+|S|M|L)(?![\w+])",
    re.IGNORECASE,
)
_UNSUPPORTED = (
    "con hang", "het hang", "san hang", "ton kho", "con size", "giu mau", "giu cho",
    "voucher", "uu dai", "giam gia", "khuyen mai", "chinh sach", "dat coc",
    "mien phi", "giao hang", "ship", "doi tra", "hoan tien", "bao hanh",
)
_SAFE_WORDS = frozenset((
    "a ai bao ban bang ben ca cai cac catalog chi cho chua co cua cu da dang day de den"
    " con do duoc dung gia ghi gio hay hien hien thi hoi khac khong kiem ke la lai lan len"
    " liet luc mau minh moi mot muon nay neu nga ngoai nhat nhieu nhu nhung noi o"
    " phien roi san se size so so sach sau the theo them thi thong thoi thue tien"
    " em nang nha nhe pham tai tim toi tren trong truoc tu tuong tu van va vay ve voi xac xem"
).split())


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
        facts.append(row)
    return facts


def _requested_size(question: str) -> Optional[str]:
    match = re.search(
        r"\bsize\s*(FREESIZE|FREE\s+SIZE|3XL|2XL|XXL|XL|XS|S\+|S|M|L)(?![A-Za-z0-9+])",
        question, re.IGNORECASE,
    )
    return match.group(1).upper().replace(" ", "") if match else None


def _price_values(line: str) -> List[int]:
    return [int(re.sub(r"\D", "", match.group(1))) for match in _PRICE_RE.finditer(line)]


def _size_values(line: str) -> List[str]:
    return [match.group(0).upper().replace(" ", "") for match in _SIZE_RE.finditer(line)]


def _contains_phrase(text: str, phrases: Sequence[str]) -> bool:
    return any(re.search(rf"\b{re.escape(phrase)}\b", text) for phrase in phrases)


def _last_source(prefix: str) -> Optional[str]:
    text = normalize_text(prefix)
    matches = list(re.finditer(r"\b(?:hien tai|catalog|the|da hien thi)\b", text))
    if not matches:
        return None
    return "displayed" if matches[-1].group(0) in {"the", "da hien thi"} else "current"


def _validate_line(line: str, fact: Dict[str, Any], question: str, *, multiple: bool) -> bool:
    name = fact["name"]
    if multiple and name.casefold() not in line.casefold():
        return False
    # Names and recorded times may contain digits unrelated to price or size.
    body = re.sub(re.escape(name), "", line, flags=re.IGNORECASE)
    body = re.sub(r"^\s*\d+[.)]\s*", "", body)
    if fact.get("displayed_at"):
        body = body.replace(fact["displayed_at"], "")
    found_prices = _price_values(body)
    body_without_prices = _PRICE_RE.sub("", body)
    if re.search(r"\d", body_without_prices):
        return False

    current_price = fact.get("price_current")
    displayed_price = fact.get("price_displayed")
    allowed_prices = {value for value in (current_price, displayed_price) if value is not None}
    if any(value not in allowed_prices for value in found_prices):
        return False
    if "price" in fact["fields"]:
        required = {current_price} if current_price is not None else {displayed_price} if displayed_price is not None else set()
        if current_price is not None and displayed_price is not None and current_price != displayed_price:
            required.add(displayed_price)
        if not required.issubset(found_prices):
            return False
    elif found_prices:
        return False

    current_sizes = fact.get("sizes_current") or []
    displayed_sizes = fact.get("sizes_displayed") or []
    requested_size = _requested_size(question)
    allowed_sizes = set(current_sizes + displayed_sizes + ([requested_size] if requested_size else []))
    found_sizes = _size_values(body_without_prices)
    if any(value not in allowed_sizes for value in found_sizes):
        return False
    if "size" in fact["fields"]:
        required_sizes = set(current_sizes or displayed_sizes)
        if current_sizes and displayed_sizes and current_sizes != displayed_sizes:
            required_sizes.update(displayed_sizes)
        if not required_sizes.issubset(found_sizes):
            return False
    elif found_sizes:
        return False

    words_only = _SIZE_RE.sub("", body_without_prices)
    if any(word not in _SAFE_WORDS for word in normalize_text(words_only).split()):
        return False

    normalized = normalize_text(line)
    if _contains_phrase(normalized, _UNSUPPORTED):
        return False
    if current_sizes and "size" in fact["fields"] and not _contains_phrase(normalized, ("liet ke", "catalog")):
        return False
    if not current_price and "price" in fact["fields"] and not _contains_phrase(normalized, ("chua xac minh", "chua kiem tra")):
        return False
    if not current_sizes and "size" in fact["fields"] and not _contains_phrase(normalized, ("chua xac minh", "chua kiem tra")):
        return False
    if ((not current_price and displayed_price and "price" in fact["fields"])
            or (not current_sizes and displayed_sizes and "size" in fact["fields"])) and not _contains_phrase(normalized, ("the", "da hien thi")):
        return False
    if ((not current_price and displayed_price and "price" in fact["fields"])
            or (not current_sizes and displayed_sizes and "size" in fact["fields"])) and "hien tai" in normalized:
        # "Chưa xác minh giá hiện tại" is safe; a current value claim is not.
        if not _contains_phrase(normalized, ("chua xac minh", "chua kiem tra")):
            return False
    if current_price is None and displayed_price is not None:
        for match in _PRICE_RE.finditer(body):
            if _last_source(body[:match.start()]) != "displayed":
                return False
    if not current_sizes and displayed_sizes:
        for match in _SIZE_RE.finditer(body_without_prices):
            if _last_source(body_without_prices[:match.start()]) != "displayed":
                return False

    if current_price is not None and displayed_price is not None and current_price != displayed_price:
        if not _contains_phrase(normalized, ("hien tai", "catalog")) or "the" not in normalized.split():
            return False
        positions = [(int(re.sub(r"\D", "", match.group(1))), match.start()) for match in _PRICE_RE.finditer(body)]
        for value, position in positions:
            source = _last_source(body[:position])
            if value == current_price and source != "current":
                return False
            if value == displayed_price and source != "displayed":
                return False
    if current_sizes and displayed_sizes and current_sizes != displayed_sizes:
        if "the" not in normalized.split() or not _contains_phrase(normalized, ("hien tai", "catalog")):
            return False
        for match in _SIZE_RE.finditer(body_without_prices):
            value = match.group(0).upper().replace(" ", "")
            source = _last_source(body_without_prices[:match.start()])
            if value in current_sizes and value not in displayed_sizes and source != "current":
                return False
            if value in displayed_sizes and value not in current_sizes and source != "displayed":
                return False
        if not all(any(
            match.group(0).upper().replace(" ", "") == value
            and _last_source(body_without_prices[:match.start()]) == "current"
            for match in _SIZE_RE.finditer(body_without_prices)
        ) for value in current_sizes):
            return False
        if not all(any(
            match.group(0).upper().replace(" ", "") == value
            and _last_source(body_without_prices[:match.start()]) == "displayed"
            for match in _SIZE_RE.finditer(body_without_prices)
        ) for value in displayed_sizes):
            return False

    changed = (
        current_price is not None and displayed_price is not None and current_price != displayed_price
    ) or bool(current_sizes and displayed_sizes and current_sizes != displayed_sizes)
    if changed and fact.get("displayed_at") and fact["displayed_at"] not in line:
        return False

    normalized_question = normalize_text(question)
    only_question = bool(re.search(r"\b(?:co moi|chi co)\s+size\b", normalized_question))
    yes_no_size_question = bool(re.search(r"\bco\s+size\s+\w+\s+(?:khong|a)\b", normalized_question))
    affirmative = bool(re.match(r"^(?:\d+[.)]\s*)?da\s+(?:dung|co)\b", normalized))
    negative = bool(re.match(r"^(?:\d+[.)]\s*)?da\s+khong\b", normalized))
    if only_question and requested_size and current_sizes:
        is_only = current_sizes == [requested_size]
        if (affirmative or _contains_phrase(normalized, ("chi co", "co moi"))) and not is_only:
            return False
        if negative and is_only:
            return False
    elif _contains_phrase(normalized, ("chi co", "co moi")) and len(current_sizes) != 1:
        return False
    if yes_no_size_question and requested_size and current_sizes:
        if affirmative and requested_size not in current_sizes:
            return False
        if negative and requested_size in current_sizes:
            return False
    if not current_sizes and (affirmative or negative) and (only_question or yes_no_size_question):
        return False
    if requested_size and current_sizes:
        has_size = requested_size in current_sizes
        normalized_size = normalize_text(requested_size)
        if re.search(rf"\bkhong\s+(?:co|liet ke)\s+size\s+{re.escape(normalized_size)}\b", normalized) and has_size:
            return False
        if re.search(rf"\bco\s+size\s+{re.escape(normalized_size)}\b", normalized) and not has_size:
            return False
    # A missing catalog size list is unknown, not evidence that a size is absent.
    for match in re.finditer(
        r"\b(?:khong|chua)\s+(?:co|duoc\s+liet\s+ke|liet\s+ke)\s+size\s+(\w+)\b"
        r"|\bsize\s+(\w+)\s+(?:khong|chua)\s+(?:co|duoc\s+liet\s+ke|liet\s+ke)\b",
        normalized,
    ):
        denied_size = (match.group(1) or match.group(2)).upper()
        if not current_sizes or denied_size in current_sizes:
            return False
    return True


def validate_product_fact_reply(reply: Any, facts: Sequence[Dict[str, Any]], question: str) -> bool:
    """Reject product assertions that are not supported by the supplied facts."""
    if not isinstance(reply, str) or not reply.strip() or len(reply) > 1200:
        return False
    if re.search(r"https?://|<[^>]+>|@", reply, re.IGNORECASE):
        return False
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    if len(lines) != len(facts):
        return False
    for index, (line, fact) in enumerate(zip(lines, facts)):
        if len(facts) > 1 and any(
            other["name"] != fact["name"] and other["name"].casefold() in line.casefold()
            for other_index, other in enumerate(facts) if other_index != index
        ):
            return False
        if not _validate_line(line, fact, question, multiple=len(facts) > 1):
            return False
    return True


def write_verified_product_reply(
    question: str, facts: Sequence[Dict[str, Any]], fallback: str,
    generate_content: Callable[..., Any],
) -> str:
    """Use one bounded LLM call, then fall back if its prose cannot be verified."""
    prompt = (
        "Viết câu trả lời tiếng Việt ngắn, tự nhiên cho câu hỏi của khách. "
        "Chỉ dùng các dữ kiện JSON dưới đây; không thêm giá, size, tình trạng tồn kho, "
        "voucher, chính sách, đặc điểm thiết kế hoặc sản phẩm khác. "
        "Danh sách size không chứng minh còn hàng. "
        "Nếu chỉ có dữ liệu trên thẻ, nói rõ chưa xác minh được thông tin hiện tại. "
        "Nếu catalog khác thẻ, nói cả giá trị hiện tại và giá trị trên thẻ đã hiển thị. "
        "Nếu có giờ hiển thị trong dữ kiện và giá trị đã đổi, nêu đúng giờ đó. "
        "Mỗi sản phẩm đúng một dòng, đúng thứ tự, ghi tên đầy đủ nếu có nhiều sản phẩm. "
        "Mỗi giá viết bằng số đầy đủ kèm đ, không viết tắt k/tr/triệu. "
        "Trả JSON duy nhất dạng {\"reply_message\": \"...\"}.\n"
        f"Câu hỏi: {question}\nDữ kiện: {json.dumps(list(facts), ensure_ascii=False)}"
    )
    try:
        response = generate_content(
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2),
            timeout=6.0,
            fallback_models=[],
        )
        payload = json.loads(getattr(response, "text", "") or "")
        reply = payload.get("reply_message") if isinstance(payload, dict) else None
        if validate_product_fact_reply(reply, facts, question):
            return reply.strip()
        logger.warning("[ProductFactReply] LLM reply failed backend fact validation")
    except Exception as exc:
        logger.warning("[ProductFactReply] Using backend fallback: %s", type(exc).__name__)
    return fallback
