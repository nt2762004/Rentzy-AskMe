"""
Execution nodes for Product Agent sub-graph.
"""

import logging
import re
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlsplit
warnings.filterwarnings("ignore")

from typing import Any, Dict, List, Optional
from google import genai
from google.genai import types

from app.core.config import settings
from app.core.greetings import strip_opening_greeting
from app.services.llm import llm_service
from app.services.agent_instructions import PRODUCT_SYSTEM_INSTRUCTION
from app.services.llm_prompt import product_price_rejection_reason, reply_rejection_reason, trusted_product_urls
from app.agents.product.state import ProductAgentState
from app.agents.product.tools import (
    search_rentzy_catalog,
    find_rentzy_products,
    get_last_tool_products,
    clear_last_tool_products,
)
from app.agents.product.prompts import (
    PRODUCT_FALLBACK_REPLY,
    VISUAL_SEARCH_GUIDANCE_REPLY,
    VISUAL_SEARCH_UPLOAD_ACTION,
    build_product_prompt,
    build_product_image_stylist_prompt,
)
from app.agents.product.constraints import parse_user_constraints
from app.agents.product.vision import product_vision_analyzer
from app.services.rentzy_catalog import rentzy_catalog_service
from app.services.product_context import catalog_size_sub_intent, normalize_text
from app.services.product_fact_response import build_product_facts, write_verified_product_reply

logger = logging.getLogger(__name__)


def _catalog_product_detail(product_id: Any) -> Optional[Dict[str, Any]]:
    """Read authoritative details by catalog ID, never by a guessed name."""
    try:
        requested_id = int(str(product_id))
        detail = rentzy_catalog_service.get_product_by_id(requested_id)
        if detail and str(detail.get("product_id")) != str(requested_id):
            logger.warning("[ProductSize:DetailMismatch] Product=%s", requested_id)
            return None
        return detail
    except (TypeError, ValueError):
        return None
    except Exception as exc:
        logger.warning("[ProductSize:DetailUnavailable] Product=%s Error=%s", product_id, type(exc).__name__)
        return None


def _hydrate_display_sizes(*groups: List[Dict[str, Any]]) -> None:
    """Enrich only cards actually shown, without changing visual identity/ranking."""
    cards = [card for group in groups for card in group]
    ids = list(dict.fromkeys(str(card.get("product_id") or "") for card in cards))
    ids = [product_id for product_id in ids if product_id.isdecimal()]
    if not ids:
        return
    with ThreadPoolExecutor(max_workers=min(4, len(ids))) as executor:
        details = dict(zip(ids, executor.map(_catalog_product_detail, ids)))
    for card in cards:
        detail = details.get(str(card.get("product_id") or ""))
        card["available_sizes"] = list(detail.get("available_sizes") or []) if detail else []


def _product_size_reply(state: ProductAgentState) -> Dict[str, Any]:
    return _product_fact_reply(state)


def _displayable_url(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    url = value.strip()
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    return url if parsed.scheme in {"http", "https"} and parsed.hostname else None


def _product_image_reply(state: ProductAgentState) -> Dict[str, Any]:
    selected = state.get("referenced_products") or []
    if len(selected) != 1:
        reply = "Nàng muốn xem ảnh của mẫu nào ạ? Nàng cho mình tên, mã hoặc số thứ tự mẫu nhé."
        cards = []
    else:
        card = dict(selected[0])
        name = card.get("name") or "mẫu Nàng chọn"
        image_url = _displayable_url(card.get("primary_image_url"))
        if not image_url:
            detail = _catalog_product_detail(card.get("product_id"))
            image_url = _displayable_url((detail or {}).get("primary_image_url"))
        if image_url:
            card["primary_image_url"] = image_url
            cards = [card]
            reply = f"Đây là ảnh của **{name}** Nàng đã xem:"
        else:
            cards = []
            detail_url = _displayable_url(card.get("product_detail_url") or card.get("detail_url"))
            reply = f"Mình chưa có ảnh để hiển thị cho **{name}** lúc này."
            if detail_url:
                reply += f" Nàng có thể xem trang sản phẩm: {detail_url}"
    return {
        "reply_message": reply, "products": cards, "sources": [], "actions": [],
        "suggest_sales": False, "suggested_options": None,
        "need_clarification": len(selected) != 1, "handled_by": "product_agent",
    }


def _valid_price(value: Any) -> Optional[int]:
    try:
        price = int(value)
        return price if price > 0 else None
    except (TypeError, ValueError):
        return None


def _price_text(value: int) -> str:
    return f"{value:,}đ".replace(",", ".")


_QUESTION_SIZE_RE = re.compile(
    r"\bsize\s*(FREESIZE|FREE\s+SIZE|3XL|2XL|XXL|XL|XS|S\+|S|M|L)(?![\w+])",
    re.IGNORECASE,
)


def _question_size(message: str) -> Optional[str]:
    match = _QUESTION_SIZE_RE.search(message)
    return match.group(1).upper().replace(" ", "") if match else None


def _asks_about_other_sizes(message: str) -> bool:
    return bool(re.search(r"\b(?:size|co)\b(?:\s+\w+){0,3}\s+khac\b", normalize_text(message)))


def _compared_size(message: str, history: List[Dict[str, Any]]) -> Optional[str]:
    explicit = _question_size(message)
    if explicit:
        return explicit
    if not _asks_about_other_sizes(message):
        return None
    # Only borrow a size from history for an elliptical follow-up. A newly
    # named/numbered product must not inherit the previous product's size.
    if not re.match(r"^(?:con|co|size)\b", normalize_text(message)):
        return None
    user_messages = [str(item.get("content") or "") for item in history if item.get("role") == "user"]
    if user_messages and normalize_text(user_messages[-1]) == normalize_text(message):
        user_messages.pop()  # Chat API saves the current user turn before invoking the graph.
    return _question_size(user_messages[-1]) if user_messages else None


def _fact_line(
    product: Dict[str, Any], detail: Optional[Dict[str, Any]], field: str,
    message: str, compared_size: Optional[str] = None,
) -> str:
    name = product.get("name") or "mẫu Nàng chọn"
    displayed_at = product.get("displayed_at")
    try:
        display_time = datetime.fromisoformat(str(displayed_at)).strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        display_time = None
    time_note = f" lúc {display_time}" if display_time else " trong phiên này"
    if field == "price":
        old = _valid_price(product.get("rental_price"))
        current = _valid_price(detail.get("rental_price")) if detail else None
        if current is not None:
            line = (
                f"Dạ, giá thuê hiện tại của **{name}** là **{_price_text(current)}** ạ."
                if old is not None and old != current else
                f"Dạ, mẫu **{name}** thuê **{_price_text(current)}** ạ."
            )
            if old is not None and old != current:
                line += f" Thẻ đã hiển thị{time_note}: **{_price_text(old)}**."
            return line
        if old is not None:
            return f"Giá thuê trên thẻ **{name}** đã hiển thị{time_note}: **{_price_text(old)}**; mình chưa xác minh được giá hiện tại."
        return f"Mình chưa xác minh được giá thuê của **{name}** lúc này."

    old_sizes = list(product.get("available_sizes") or [])
    current_sizes = list(detail.get("available_sizes") or []) if detail else []
    if current_sizes:
        size_text = ", ".join(current_sizes)
        wanted = _question_size(message)
        available = {size.upper().replace(" ", "") for size in current_sizes}
        if _asks_about_other_sizes(message):
            if len(available) == 1:
                line = f"Dạ, mẫu **{name}** chỉ được ghi size **{size_text}** thôi ạ."
            elif compared_size and compared_size in available:
                others = [size for size in current_sizes if size.upper().replace(" ", "") != compared_size]
                line = (
                    f"Dạ, ngoài size **{compared_size}**, mẫu **{name}** còn được ghi "
                    f"size **{', '.join(others)}** ạ."
                )
            else:
                line = f"Dạ, mẫu **{name}** được ghi các size **{size_text}** ạ."
        elif wanted:
            only_question = bool(re.search(r"\b(?:có mỗi|chỉ có)\s+size\b", message, re.IGNORECASE))
            if only_question and available == {wanted}:
                line = f"Dạ đúng rồi, mẫu **{name}** chỉ được ghi size **{wanted}** thôi ạ."
            elif only_question:
                line = f"Dạ không ạ, mẫu **{name}** được ghi các size **{size_text}**."
            else:
                line = (
                    f"Dạ, mẫu **{name}** được ghi size **{wanted}** ạ. Các size được ghi: **{size_text}**."
                    if wanted in available else
                    f"Dạ, mẫu **{name}** không ghi size **{wanted}** ạ; mẫu được ghi size **{size_text}**."
                )
        else:
            line = f"Dạ, mẫu **{name}** được ghi size **{size_text}** ạ."
        if old_sizes and old_sizes != current_sizes:
            line = line.replace("Dạ, ", "Dạ, hiện tại ", 1)
            line += f" Thẻ đã hiển thị{time_note}: **{', '.join(old_sizes)}**."
        return line
    if old_sizes:
        return f"Size trên thẻ **{name}** đã hiển thị{time_note}: **{', '.join(old_sizes)}**; mình chưa xác minh được size hiện tại."
    url = (detail or product).get("detail_url") or product.get("product_detail_url")
    line = f"Mình chưa xác minh được size của **{name}** từ API Rentzy lúc này."
    if isinstance(url, str) and url.startswith("https://rentzy.vn/"):
        line += f" Nàng có thể xem trang sản phẩm: {url}"
    return line


def _product_fact_reply(state: ProductAgentState) -> Dict[str, Any]:
    referenced = state.get("referenced_products") or ([state["focused_product"]] if state.get("focused_product") else [])
    if not referenced:
        reply = "Nàng muốn hỏi mẫu nào ạ? Nàng cho mình tên, mã hoặc số thứ tự mẫu nhé."
    else:
        fields = ["size"] if state.get("sub_intent") == "product_size" else ["price"]
        if state.get("sub_intent") == "product_price_size":
            fields = ["price", "size"]
        details = {str(item.get("product_id")): _catalog_product_detail(item.get("product_id")) for item in referenced}
        compared_size = _compared_size(state.get("message") or "", state.get("chat_history") or []) if len(referenced) == 1 else None
        blocks = []
        for index, product in enumerate(referenced, 1):
            detail = details.get(str(product.get("product_id")))
            lines = [_fact_line(product, detail, field, state.get("message") or "", compared_size) for field in fields]
            blocks.append((f"{index}. " if len(referenced) > 1 else "") + " ".join(lines))
        fallback = "\n".join(blocks)
        facts = build_product_facts(referenced, details, fields)
        if facts and len(facts) == 1 and _asks_about_other_sizes(state.get("message") or ""):
            if compared_size in facts[0].get("sizes_current", []):
                facts[0]["compared_size"] = compared_size
        reply = write_verified_product_reply(
            state.get("message") or "", facts, fallback, llm_service.generate_content,
        )
    return {
        "reply_message": reply,
        "sources": [], "products": [], "actions": [],
        "suggest_sales": False, "suggested_options": None,
        "need_clarification": not bool(referenced),
        "handled_by": "product_agent",
    }


# ---------------------------------------------------------------------------
# Helper: Xây truy vấn gợi ý từ thuộc tính ảnh, không suy đoán danh tính mẫu
# ---------------------------------------------------------------------------
def _build_visual_recommendation_query(analysis: Dict[str, Any]) -> str:
    placeholders = {
        "",
        "trang phục",
        "trang phục dạ hội / dự tiệc",
        "thiết kế may đo / brand chưa công bố",
    }
    values = [
        analysis.get("category"),
        analysis.get("main_color"),
        analysis.get("material"),
        analysis.get("silhouette"),
        analysis.get("model_name"),
    ]
    terms: List[str] = []
    normalized_terms = set()
    for value in values:
        clean = str(value or "").strip()
        normalized = clean.lower()
        if clean and normalized not in placeholders and normalized not in normalized_terms:
            terms.append(clean)
            normalized_terms.add(normalized)
    return " ".join(terms) if terms else "đầm váy thời trang"


# ---------------------------------------------------------------------------
# Helper: Kiểm tra tiêu chí tìm kiếm cụ thể (Concrete Criteria)
# ---------------------------------------------------------------------------
def has_concrete_criteria(message: str) -> bool:
    """
    Kiểm tra xem câu hỏi của người dùng đã có tiêu chí tìm kiếm cụ thể chưa.
    Tiêu chí cụ thể bao gồm ít nhất một trong các yếu tố:
    - Loại sự kiện cụ thể: tiệc cưới, đám cưới, công ty, gala, dạ hội, prom, sinh nhật, chụp ảnh, kỷ niệm, du lịch, công sở...
    - Kiểu dáng / danh mục cụ thể: áo dài, đầm dạ hội, váy cưới, đuôi cá, váy ngắn, xòe, maxi, corset, vest, blazer, cúp ngực, bodycon...
    - Màu sắc cụ thể: trắng, kem, đen, đỏ, hồng, xanh, vàng, tím, cam, be, pastel, ánh kim...
    - Size cụ thể: size s, size m, size l, size xl, freesize...
    - Ngân sách / giá: dưới 500k, 300k - 500k, triệu, k...
    - Tên sản phẩm cụ thể: ruffled, angelica, velvet, josep...
    """
    msg = message.lower().strip()

    concrete_occasions = [
        "tiệc cưới", "đám cưới", "công ty", "gala", "dạ hội", "prom",
        "sinh nhật", "kỷ niệm", "ngoại cảnh", "chụp ảnh", "bưng quả",
        "phù dâu", "du lịch", "công sở", "đi làm", "hẹn hò"
    ]
    concrete_categories = [
        "áo dài", "đầm dạ hội", "váy cưới", "đuôi cá", "váy ngắn",
        "váy xòe", "váy suông", "maxi", "chân váy", "set đồ",
        "corset", "vest", "blazer", "cúp ngực", "trễ vai", "xẻ tà", "bodycon"
    ]
    concrete_colors = [
        "trắng", "đen", "đỏ", "hồng", "xanh", "vàng", "tím",
        "cam", "be", "kem", "nude", "pastel", "ánh kim"
    ]
    concrete_sizes = [
        "size xs", "size s", "size m", "size l", "size xl", "size xxl",
        "size 2xl", "freesize", "free size"
    ]
    concrete_prices = [
        "dưới", "triệu", "ngàn", "nghìn", "k", "tr", "đ"
    ]
    specific_names = [
        "ruffled", "angelica", "velvet", "josep", "seraphina", "aurora", "celeste"
    ]

    has_size = any(s in msg for s in concrete_sizes) or bool(re.search(r"\bsize\s*[:=\s]*[a-z0-9]+", msg))
    has_price = any(p in msg for p in concrete_prices) and bool(re.search(r"\d+\s*(k|tr|triệu|đ|ngàn)", msg) or "dưới" in msg)
    has_occasion = any(o in msg for o in concrete_occasions)
    has_category = any(c in msg for c in concrete_categories)
    has_color = any(c in msg for c in concrete_colors)
    has_name = any(n in msg for n in specific_names)

    return any([has_occasion, has_category, has_color, has_size, has_price, has_name])


# ---------------------------------------------------------------------------
# Helper: Kiểm tra câu hỏi tiếp nối / tham chiếu ngữ cảnh (Contextual Follow-up)
# ---------------------------------------------------------------------------
def is_contextual_followup(
    message: str,
    chat_history: Any = None,
    focused_product: Any = None,
) -> bool:
    """
    Kiểm tra xem câu hỏi của người dùng có phải là câu hỏi tiếp nối / tham chiếu
    đến bức ảnh vừa tra cứu hoặc trang phục vừa được trao đổi trong phiên hay không.
    """
    msg = message.lower().strip()

    reference_patterns = [
        "vừa mới", "vừa tra", "vừa gửi", "vừa rồi", "lúc nãy", "hồi nãy", "nãy",
        "ảnh nãy", "ảnh đó", "ảnh gì", "tra ảnh", "ảnh vừa", "bức ảnh", "tấm ảnh", "hình nãy",
        "mẫu này", "mẫu đó", "mẫu vừa", "váy này", "váy đó", "váy vừa",
        "đầm này", "đầm đó", "đầm vừa", "chiếc này", "chiếc đó", "cái này", "cái đó",
        "hãng nào", "thương hiệu gì", "của ai", "tên gì", "mẫu gì",
        "vừa hỏi", "vừa nhắn", "vừa nói", "vừa tìm", "hỏi gì", "nhắn gì", "nói gì",
        "trước đó", "trước nữa", "trước đó nữa", "bộ trước", "váy trước", "ảnh trước",
        "chiếc trước", "mẫu trước", "câu trước", "lần trước", "đầu tiên", "bộ nào", "váy nào",
        "đầm nào", "chiếc nào", "mẫu nào", "vừa hỏi về", "hỏi về bộ", "hỏi về váy", "bộ kia", "váy kia"
    ]
    has_ref_keyword = any(kw in msg for kw in reference_patterns)

    has_image_in_history = False
    if chat_history:
        for m in chat_history:
            content = m.get("content", "").lower()
            if any(marker in content for marker in [
                "nhận diện trang phục", "thương hiệu:", "mẫu thiết kế",
                "[đã gửi một hình ảnh trang phục]", "google lens", "đặc trưng:", "váy", "đầm"
            ]):
                has_image_in_history = True
                break

    has_focused = bool(focused_product)

    if has_ref_keyword and (has_image_in_history or has_focused or (chat_history and len(chat_history) > 1)):
        return True

    if any(q in msg for q in [
        "tra ảnh gì", "vừa gửi gì", "ảnh gì vậy", "vừa tìm gì", "mẫu gì thế", "vừa hỏi gì",
        "tôi vừa hỏi gì", "vừa nhắn gì", "vừa nói gì", "vừa hỏi về", "bộ nào", "váy nào"
    ]):
        return True

    return False


# ---------------------------------------------------------------------------
# Node 1: Analyze Query — nhận diện sub-intent & phân loại giai đoạn làm rõ (Clarification)
# ---------------------------------------------------------------------------
def analyze_product_query_node(state: ProductAgentState) -> Dict[str, Any]:
    """
    Rule-based sub-intent detection và phân loại giai đoạn:
    - Giai đoạn làm rõ (Clarification): Chọn tiêu chí lọc, câu hỏi chung chung, mới xác định nhu cầu -> need_clarification=True, products=[]
    - Giai đoạn tìm kiếm cụ thể: Khách đã nêu đủ tiêu chí (tiệc cưới, gala, màu, size, dáng) -> need_clarification=False, thực hiện vector search.
    - Giai đoạn gửi ảnh: Khách gửi kèm ảnh -> sub_intent="image_consultation", chuyển sang Gemini Vision đàm thoại tự nhiên.
    """
    if state.get("image_bytes"):
        logger.info("  └── [ProductAgent:SubIntent] Nhận thấy ảnh đính kèm -> sub_intent='image_consultation'")
        return {
            "sub_intent": "image_consultation",
            "need_clarification": False,
            "suggested_options": None,
        }

    if state.get("intent_detail") == "visual_search_guidance":
        logger.info("  └── [ProductAgent:SubIntent] LLM detected visual_search_guidance")
        return {
            "sub_intent": "visual_search_guidance",
            "need_clarification": False,
            "suggested_options": None,
        }

    if state.get("ambiguous_products"):
        return {
            "sub_intent": "product_reference_ambiguous",
            "need_clarification": False,
            "suggested_options": None,
        }

    if state.get("sub_intent") == "product_image":
        return {"sub_intent": "product_image", "need_clarification": False, "suggested_options": None}

    if state.get("sub_intent") == "product_history":
        return {"sub_intent": "product_history", "need_clarification": False, "suggested_options": None}

    if state.get("sub_intent") in {"product_price", "product_size", "product_price_size"}:
        return {
            "sub_intent": state["sub_intent"],
            "need_clarification": False,
            "suggested_options": None,
            "focused_product": (state.get("referenced_products") or [state.get("focused_product")])[0],
        }

    if state.get("referenced_products") or state.get("focused_product"):
        guarded_size_intent = catalog_size_sub_intent(state["message"])
        if guarded_size_intent:
            return {
                "sub_intent": guarded_size_intent,
                "need_clarification": False,
                "suggested_options": None,
                "focused_product": (state.get("referenced_products") or [state.get("focused_product")])[0],
            }

    # Supervisor has already classified natural-language intent once. Keep
    # product provenance/focus in backend, but do not classify the text again.
    if state.get("classification_status") == "success":
        sub_intent = state.get("sub_intent") or "general"
        if state.get("referenced_products"):
            if sub_intent not in {"product_price", "product_size", "product_price_size", "image_inquiry"}:
                sub_intent = "image_inquiry"
            return {
                "sub_intent": sub_intent,
                "need_clarification": False,
                "suggested_options": None,
                "focused_product": state["referenced_products"][0],
            }
        return {
            "sub_intent": sub_intent,
            "need_clarification": bool(state.get("need_clarification")),
            "suggested_options": state.get("suggested_options"),
        }

    if state.get("referenced_products"):
        msg = state["message"].lower().strip()
        return {
            "sub_intent": "product_price" if any(word in msg for word in ["giá", "bao nhiêu", "nhiêu tiền"]) else "image_inquiry",
            "need_clarification": False,
            "suggested_options": None,
            "focused_product": state["referenced_products"][0],
        }

    msg = state["message"].lower().strip()

    # 1. Kiểm tra câu hỏi tiếp nối ngữ cảnh / tham chiếu ảnh hoặc sản phẩm vừa trao đổi
    chat_hist = state.get("chat_history") or []
    focused_prod = state.get("focused_product")
    if is_contextual_followup(msg, chat_history=chat_hist, focused_product=focused_prod):
        if any(kw in msg for kw in [
            "ảnh", "hình", "vừa tra", "tra gì", "gửi gì", "hỏi gì", "nhắn gì", "nói gì",
            "vừa hỏi", "vừa tìm", "bộ nào", "váy nào", "đầm nào", "chiếc nào", "mẫu nào",
            "trước đó", "trước nữa", "trước", "vừa rồi", "lúc nãy", "nãy", "hãng nào",
            "thương hiệu", "tên gì", "mẫu gì", "bộ trước", "váy trước", "ảnh trước", "lần trước", "đầu tiên"
        ]):
            sub_intent = "image_inquiry"
        elif any(kw in msg for kw in ["giá", "nhiêu tiền", "chi phí", "bao nhiêu"]):
            sub_intent = "product_price"
        else:
            has_image_in_history = any("nhận diện trang phục" in m.get("content", "").lower() for m in chat_hist)
            sub_intent = "image_inquiry" if has_image_in_history else "product_search"

        logger.info(
            "[ProductAgent:SubIntent] contextual_followup sub_intent=%s",
            sub_intent,
        )
        return {
            "sub_intent": sub_intent,
            "need_clarification": False,
            "suggested_options": None,
        }

    sub_intent = "general"

    if any(kw in msg for kw in ["nên thuê hay mua", "thuê hay thanh lý", "dùng 1 lần thì nên", "tư vấn thuê hay mua"]):
        sub_intent = "rent_vs_liquidation"
    elif any(kw in msg for kw in ["thanh lý", "tly", "thanh ly", "đồ cũ", "pass đồ", "mua thanh lý"]):
        sub_intent = "liquidation_items"
    elif any(kw in msg for kw in ["giá bao nhiêu", "nhiêu tiền", "giá thuê cái này", "báo giá váy", "chi phí thuê"]):
        sub_intent = "product_price"
    elif any(kw in msg for kw in ["tìm", "có mẫu", "mẫu nào", "váy", "đầm", "áo dài", "đi tiệc", "dạ hội", "size", "màu", "tiệc", "cưới", "triệu", "dưới"]) or has_concrete_criteria(msg):
        sub_intent = "product_search"

    need_clarification = False
    suggested_options = None

    if any(k in msg for k in [
        "tìm theo loại sự kiện", "theo loại sự kiện", "theo sự kiện", "chọn sự kiện",
        "phù hợp cho sự kiện", "cho sự kiện", "đi sự kiện", "tìm trang phục cho sự kiện",
        "trang phục phù hợp cho sự kiện"
    ]):
        need_clarification = True
        suggested_options = ["Tiệc cưới", "Sự kiện công ty", "Dạ hội / Gala", "Chụp ảnh"]
    elif any(k in msg for k in ["tìm theo phong cách", "theo phong cách", "chọn phong cách"]):
        need_clarification = True
        suggested_options = ["Sang trọng / Quyến rũ", "Thanh lịch / Nhẹ nhàng", "Trẻ trung / Năng động", "Cổ điển / Vintage"]
    elif any(k in msg for k in ["tìm theo màu sắc", "theo màu sắc", "chọn màu", "theo màu"]):
        need_clarification = True
        suggested_options = ["Màu trắng / Kem", "Màu hồng pastel", "Màu đỏ nổi bật", "Màu đen sang trọng"]
    elif any(k in msg for k in ["tìm theo ngân sách", "theo ngân sách", "theo giá"]):
        need_clarification = True
        suggested_options = ["Dưới 300k", "300k - 500k", "500k - 800k", "Trên 800k"]
    elif sub_intent in ["product_search", "general"] and not has_concrete_criteria(msg):
        need_clarification = True
        if any(k in msg for k in ["sự kiện", "đi tiệc", "dịp"]):
            suggested_options = ["Tiệc cưới", "Sự kiện công ty", "Dạ hội / Gala", "Chụp ảnh"]
        else:
            suggested_options = [
                "👗 Đầm dạ hội sang trọng",
                "✨ Đầm maxi / Dáng dài",
                "💃 Đầm ngắn trẻ trung",
                "💎 Set đồ & Áo vest thiết kế",
                "🌸 Áo dài thiết kế",
                "💰 Giá thuê dưới 300k",
            ]
    elif state.get("need_clarification") and not has_concrete_criteria(msg):
        need_clarification = True
        suggested_options = [
            "👗 Đầm dạ hội sang trọng",
            "✨ Đầm maxi / Dáng dài",
            "💃 Đầm ngắn trẻ trung",
            "💎 Set đồ & Áo vest thiết kế",
            "🌸 Áo dài thiết kế",
            "💰 Giá thuê dưới 300k",
        ]

    logger.info(
        "[ProductAgent:SubIntent] sub_intent=%s need_clarification=%s",
        sub_intent,
        need_clarification,
    )
    return {
        "sub_intent": sub_intent,
        "need_clarification": need_clarification,
        "suggested_options": suggested_options,
    }


# ---------------------------------------------------------------------------
# Node 2: Retrieve catalog products without querying the knowledge index
# ---------------------------------------------------------------------------
def retrieve_product_knowledge_node(state: ProductAgentState) -> Dict[str, Any]:
    """Use displayed session data or the live catalog for product questions."""
    sub_intent = state.get("sub_intent", "general")
    products: List[Dict[str, Any]] = []
    if (settings.ENABLE_PRODUCT_RECOMMENDATIONS
            and not state.get("need_clarification")
            and sub_intent == "product_search"):
        try:
            constraints = parse_user_constraints(state["message"])
            query_text = state["message"]
            clean_msg = state["message"].strip().lower()

            if clean_msg in ["tiệc cưới", "đám cưới"]:
                query_text = "đầm đi tiệc cưới sang trọng thanh lịch"
            elif clean_msg in ["sự kiện công ty", "công ty"]:
                query_text = "trang phục sự kiện công ty lịch sự thanh lịch"
            elif clean_msg in ["dạ hội / gala", "dạ hội", "gala"]:
                query_text = "đầm dạ hội gala quyến rũ sang trọng"
            elif clean_msg in ["chụp ảnh", "chụp ảnh ngoại cảnh"]:
                query_text = "váy đầm chụp ảnh ngoại cảnh nổi bật tôn dáng"
            elif any(b in clean_msg for b in ["300k", "500k", "800k", "dưới", "triệu"]) and not any(w in clean_msg for w in ["đầm", "váy", "áo", "quần", "set"]):
                query_text = "đầm váy dự tiệc sang trọng thanh lịch"

            products = find_rentzy_products(
                query_text,
                min_price=constraints.get("min_price"),
                max_price=constraints.get("max_price"),
                size=constraints.get("size"),
                category=constraints.get("category"),
                color=constraints.get("color"),
                limit=3,
            )
            logger.info("[ProductAgent:CatalogAPI] result_count=%d", len(products))
        except Exception as exc:
            logger.warning("[ProductAgent:CatalogDB] error_type=%s", type(exc).__name__)
    else:
        if not settings.ENABLE_PRODUCT_RECOMMENDATIONS:
            logger.info("  └── [ProductAgent:Knowledge] Tính năng recommend sản phẩm đang tạm tắt (products=[])")

    logger.info("  └── [ProductAgent:Knowledge] Catalog/session only: %d products", len(products))
    return {
        "retrieved_chunks": [],
        "sources": [],
        "products": products,
    }


# ---------------------------------------------------------------------------
# Node 3: Generate Response — Gemini với prompt chuyên biệt Stylist & Product
# ---------------------------------------------------------------------------
def generate_product_response_node(state: ProductAgentState) -> Dict[str, Any]:
    """
    Sinh câu trả lời bằng Gemini với prompt chuyên biệt của Product Agent.
    Nếu có ảnh: Kích hoạt catalog-first retrieval; Lens chỉ là external fallback.
    Nếu need_clarification == True: Hỏi làm rõ nhu cầu theo đúng chủ đề, KHÔNG kèm sản phẩm và KHÔNG đưa Showroom/Hotline.
    """
    if state.get("sub_intent") == "visual_search_guidance":
        return {
            "reply_message": VISUAL_SEARCH_GUIDANCE_REPLY,
            "sources": [],
            "products": [],
            "actions": [dict(VISUAL_SEARCH_UPLOAD_ACTION)],
            "suggest_sales": False,
            "suggested_options": None,
            "need_clarification": False,
            "handled_by": "product_agent",
        }

    if state.get("sub_intent") == "product_image":
        return _product_image_reply(state)

    if state.get("sub_intent") == "product_history":
        products = state.get("referenced_products") or []
        reply = (
            "Các mẫu Nàng đã xem trong phiên:\n" + "\n".join(
                f"{index}. **{item.get('name') or item.get('product_id')}**"
                + (f" — {item.get('brand_name') or item.get('brand')}" if item.get('brand_name') or item.get('brand') else "")
                for index, item in enumerate(products, 1)
            )
            if products else "Mình chưa thấy kết quả sản phẩm nào đã hiển thị trong phiên này."
        )
        return {"reply_message": reply, "sources": [], "products": [], "actions": [],
                "suggest_sales": False, "suggested_options": None, "need_clarification": False,
                "handled_by": "product_agent"}

    if state.get("sub_intent") == "product_reference_ambiguous":
        candidates = state.get("ambiguous_products") or []
        names = []
        for item in candidates:
            label = item.get("name") or item.get("product_id")
            location = (
                f"lượt hiển thị {int(item['context_index']) + 1}, mẫu {item.get('result_position', 1)}"
                if item.get("context_index") is not None else None
            )
            names.append(f"{label} ({location})" if location else label)
        reply = (
            f"Mình mới thấy mẫu {names[0]} trong các kết quả đã hiển thị, chưa có mẫu ở vị trí Nàng nhắc tới. "
            "Nàng muốn hỏi mẫu này hay gửi thêm ảnh ạ?"
            if len(names) == 1 else
            "Nàng đang nhắc tới mẫu nào trong các mẫu đã xem: "
            + ", ".join(filter(None, names)) + "? Nàng cho mình tên hoặc mã mẫu nhé."
        )
        return {
            "reply_message": reply,
            "sources": [],
            "products": [],
            "actions": [],
            "suggest_sales": False,
            "suggested_options": None,
            "need_clarification": True,
            "handled_by": "product_agent",
        }

    if state.get("image_bytes"):
        clean_bytes = state["image_bytes"]
        user_msg = state.get("message") or ""

        logger.info(
            "  └── [ProductAgent:Vision] Khởi chạy Catalog-first Visual Retrieval (Size: %d KB)...",
            len(clean_bytes) // 1024,
        )

        products: List[Dict[str, Any]] = []
        recommendation_products: List[Dict[str, Any]] = []
        visual_result_type: Optional[str] = None
        try:
            vision_result = product_vision_analyzer.analyze_image(
                image_bytes=clean_bytes,
                user_message=user_msg,
            )
            reply = vision_result.get("reply_message") or PRODUCT_FALLBACK_REPLY
            visual_result_type = vision_result.get("visual_result_type")
            analysis = vision_result.get("analysis", {})
            rentzy_product = vision_result.get("rentzy_product") or analysis.get("rentzy_product")
            rentzy_products = (
                vision_result.get("rentzy_products")
                or analysis.get("rentzy_products")
                or ([rentzy_product] if rentzy_product else [])
            )
            raw_recommendations = (
                vision_result.get("recommendation_products")
                or analysis.get("recommendation_products")
                or []
            )
            seen_product_ids = set()
            for rentzy_product in rentzy_products[:4]:
                if not rentzy_product or not rentzy_product.get("product_id"):
                    continue
                product_id = str(rentzy_product.get("product_id"))
                if product_id in seen_product_ids:
                    continue
                seen_product_ids.add(product_id)
                raw_score = float(rentzy_product.get("confidence_score") or 0.0)
                normalized_score = raw_score / 100.0 if raw_score > 1.0 else raw_score
                normalized_score = max(0.0, min(1.0, normalized_score))
                products.append({
                    "product_id": product_id,
                    "name": rentzy_product.get("name") or analysis.get("model_name") or "Sản phẩm Rentzy",
                    "brand_name": rentzy_product.get("brand"),
                    "category": rentzy_product.get("category") or analysis.get("category") or "Trang phục",
                    "color": analysis.get("main_color"),
                    "rental_price": int(rentzy_product.get("rental_price") or 0),
                    "brand_price": rentzy_product.get("original_price") or rentzy_product.get("sale_price"),
                    "available_sizes": rentzy_product.get("available_sizes") or [],
                    "primary_image_url": rentzy_product.get("primary_image_url"),
                    "product_detail_url": rentzy_product.get("detail_url"),
                    "status": "active",
                    "description": rentzy_product.get("description") or "",
                    "similarity_score": normalized_score,
                    "rerank_reason": rentzy_product.get("rerank_reason"),
                    "match_type": (
                        rentzy_product.get("match_type")
                        or ("exact" if rentzy_product.get("is_exact_design_match") else "catalog_visual_match")
                    ),
                })
            if visual_result_type is None and products:
                visual_result_type = (
                    "exact_match"
                    if products[0].get("match_type") == "exact"
                    else "similar_match"
                )
            if visual_result_type == "no_confident_match":
                products = []
                recommendation_source = "visual_candidates"
                if not raw_recommendations:
                    recommendation_source = "live_catalog"
                    constraints = parse_user_constraints(user_msg)
                    fallback_query = _build_visual_recommendation_query(analysis)
                    try:
                        raw_recommendations = find_rentzy_products(
                            fallback_query,
                            min_price=constraints.get("min_price"),
                            max_price=constraints.get("max_price"),
                            size=constraints.get("size"),
                            color=constraints.get("color"),
                            category=constraints.get("category"),
                            limit=4,
                        )
                    except Exception as recommendation_exc:
                        logger.warning(
                            "  ├── [CatalogRetrieval:RecommendationsUnavailable] %s",
                            recommendation_exc,
                        )
                        raw_recommendations = []

                seen_recommendation_ids = set()
                for recommendation in raw_recommendations[:4]:
                    product_id = str(recommendation.get("product_id") or "")
                    if not product_id or product_id in seen_recommendation_ids:
                        continue
                    seen_recommendation_ids.add(product_id)
                    raw_score = float(
                        recommendation.get("similarity_score")
                        or recommendation.get("confidence_score")
                        or 0.0
                    )
                    normalized_score = raw_score / 100.0 if raw_score > 1.0 else raw_score
                    recommendation_products.append({
                        "product_id": product_id,
                        "name": recommendation.get("name") or "Thiết kế tại Rentzy",
                        "brand_name": recommendation.get("brand") or recommendation.get("brand_name"),
                        "category": recommendation.get("category") or "Trang phục",
                        "color": recommendation.get("color") or analysis.get("main_color"),
                        "rental_price": int(recommendation.get("rental_price") or 0),
                        "brand_price": recommendation.get("original_price") or recommendation.get("sale_price"),
                        "available_sizes": recommendation.get("available_sizes") or [],
                        "primary_image_url": recommendation.get("primary_image_url"),
                        "product_detail_url": recommendation.get("detail_url") or recommendation.get("product_detail_url"),
                        "status": "active",
                        "description": recommendation.get("description") or "",
                        "similarity_score": max(0.0, min(1.0, normalized_score)),
                        "rerank_reason": None,
                        "match_type": None,
                        "recommendation_reason": recommendation.get("recommendation_reason") or "Thiết kế tham khảo từ catalog Rentzy",
                    })
                if recommendation_products and "Gợi ý tham khảo" not in reply:
                    reply += (
                        "\n• **Gợi ý tham khảo:** Nàng có thể xem thêm một số thiết kế "
                        "trong catalog Rentzy bên dưới."
                    )
                logger.info(
                    "  ├── [CatalogRetrieval:Recommendations] Source=%s Count=%d",
                    recommendation_source,
                    len(recommendation_products),
                )
            _hydrate_display_sizes(products, recommendation_products)
            if products:
                focused_prod = dict(products[0])
            elif visual_result_type == "no_confident_match":
                focused_prod = None
            else:
                focused_prod = {
                    "name": analysis.get("model_name") or "Trang phục dạ hội",
                    "brand": analysis.get("brand_or_designer") or "Thiết kế may đo",
                    "category": analysis.get("category") or "Đầm dạ hội",
                    "features": analysis.get("silhouette") or analysis.get("material", ""),
                }
        except Exception as exc:
            logger.error("[ProductAgent:Vision] error_type=%s", type(exc).__name__)
            reply = (
                "Dạ Rentzy đã nhận được bức ảnh từ Nàng nhưng tạm thời kết nối thị giác đang bận. "
                "Nàng có thể gửi lại hoặc nhắn tin miêu tả thêm kiểu dáng để Rentzy tư vấn chi tiết nhé!"
            )
            focused_prod = None

        return {
            "reply_message": reply,
            "sources": [],
            "products": products,
            "suggest_sales": False,
            "suggested_options": None,
            "need_clarification": False,
            "handled_by": "product_agent",
            "focused_product": focused_prod,
            "actions": [],
            "visual_result_type": visual_result_type,
            "recommendation_products": recommendation_products,
        }

    if state.get("sub_intent") in {"product_size", "product_price_size", "product_price"}:
        return _product_fact_reply(state)

    need_clarification = state.get("need_clarification", False)
    msg = state["message"].lower().strip()

    ask_contact = any(k in msg for k in [
        "showroom ở đâu", "địa chỉ ở đâu", "cho xin địa chỉ", "địa chỉ showroom",
        "hotline", "số điện thoại", "gặp nhân viên", "tư vấn viên", "gặp tư vấn"
    ])

    if need_clarification:
        suggested_options = state.get("suggested_options")
        if any(k in msg for k in [
            "tìm theo loại sự kiện", "theo loại sự kiện", "theo sự kiện", "chọn sự kiện",
            "phù hợp cho sự kiện", "cho sự kiện", "đi sự kiện", "tìm trang phục cho sự kiện",
            "trang phục phù hợp cho sự kiện", "sự kiện"
        ]):
            reply = (
                "Chào Nàng! Rentzy có rất nhiều mẫu thiết kế được may riêng cho từng dịp sự kiện khác nhau.\n\n"
                "Nàng dự định tham dự sự kiện nào dưới đây để Rentzy gợi ý các mẫu đầm chuẩn gu và tôn dáng nhất nhé:"
            )
            suggested_options = ["Tiệc cưới", "Sự kiện công ty", "Dạ hội / Gala", "Chụp ảnh"]
        elif any(k in msg for k in ["tìm theo phong cách", "theo phong cách"]):
            reply = (
                "Dạ Nàng! Nàng muốn hướng tới phong cách thời trang nào để Rentzy tư vấn đúng gu nhất cho Nàng nhé:"
            )
            suggested_options = ["Sang trọng / Quyến rũ", "Thanh lịch / Nhẹ nhàng", "Trẻ trung / Năng động", "Cổ điển / Vintage"]
        elif any(k in msg for k in ["tìm theo màu sắc", "theo màu sắc", "chọn màu"]):
            reply = (
                "Dạ Nàng! Nàng đang ưu tiên trang phục màu sắc nào nhất cho buổi tiệc ạ:"
            )
            suggested_options = ["Màu trắng / Kem", "Màu hồng pastel", "Màu đỏ nổi bật", "Màu đen sang trọng"]
        elif any(k in msg for k in ["tìm theo ngân sách", "theo ngân sách", "theo giá"]):
            reply = (
                "Dạ Nàng! Nàng dự kiến ngân sách thuê trong khoảng nào để Rentzy lọc mẫu phù hợp nhất ạ:"
            )
            suggested_options = ["Dưới 300k", "300k - 500k", "500k - 800k", "Trên 800k"]
        else:
            reply = (
                "Chào Nàng! Nàng có thể mô tả trang phục cần tìm (như màu sắc, kiểu dáng, ngân sách hoặc dịp tiệc) hoặc chọn nhanh các danh mục đặc trưng của Rentzy dưới đây nhé:"
            )
            suggested_options = [
                "👗 Đầm dạ hội sang trọng",
                "✨ Đầm maxi / Dáng dài",
                "💃 Đầm ngắn trẻ trung",
                "💎 Set đồ & Áo vest thiết kế",
                "🌸 Áo dài thiết kế",
                "💰 Giá thuê dưới 300k",
            ]

        logger.info("  └── [ProductAgent:Clarify] Giai đoạn làm rõ nhu cầu -> Hỏi theo chủ đề (Zero product cards, Zero showroom/hotline)")
        return {
            "reply_message": reply,
            "sources": [],
            "products": [],
            "suggest_sales": False,
            "suggested_options": suggested_options,
            "need_clarification": True,
            "handled_by": "product_agent",
        }

    products = state.get("products") or []
    chunks = list(state.get("retrieved_chunks") or [])

    if products:
        chunks.append("\nDanh sách sản phẩm được catalog Rentzy liệt kê:")
        for p in products:
            price_str = f"{p['rental_price']:,}đ".replace(",", ".")
            sizes_str = ", ".join(p.get("available_sizes") or []) or "Chưa có thông tin size"
            chunks.append(f"- {p['name']} (Giá thuê: {price_str} / gói 3 ngày | Size: {sizes_str})")

    context_str = (
        "\n".join(chunks)
        if chunks
        else "Rentzy sở hữu bộ sưu tập đa dạng các mẫu đầm dạ hội, váy tiệc thiết kế và trang phục cưới cao cấp."
    )

    is_first_turn = state.get("is_first_turn", False)
    sub_intent = state.get("sub_intent", "general")
    prompt = build_product_prompt(
        context_str=context_str,
        message=state["message"],
        sub_intent=sub_intent,
        chat_history=state.get("chat_history"),
        focused_product=(
            state.get("focused_product")
            if state.get("referenced_products") or sub_intent in ("product_price", "image_inquiry")
            else None
        ),
        referenced_products=state.get("referenced_products"),
        is_first_turn=is_first_turn,
        contact_verified=bool(state.get("contact_verified")),
    )

    clear_last_tool_products()

    # Chỉ gọi Gemini Tool-Calling khi ENABLE_PRODUCT_RECOMMENDATIONS=True và đang trong luồng tìm kiếm cụ thể
    if settings.ENABLE_PRODUCT_RECOMMENDATIONS and sub_intent in ["product_search", "product_price"]:
        logger.info(
            "  └── [ProductAgent:LLM] Generating response via Gemini Tool-Calling (model pool: %s, tool=search_rentzy_catalog)...",
            llm_service.get_model_pool(),
        )
        try:
            reply = llm_service.send_chat_message(
                prompt=prompt,
                tools=[search_rentzy_catalog],
                temperature=0.2,
                system_instruction=PRODUCT_SYSTEM_INSTRUCTION,
            ) or PRODUCT_FALLBACK_REPLY
        except Exception as exc:
            logger.error("[ProductAgent:LLM] tool_calling_error type=%s", type(exc).__name__)
            try:
                res = llm_service.generate_content(
                    contents=prompt,
                    config=types.GenerateContentConfig(system_instruction=PRODUCT_SYSTEM_INSTRUCTION),
                )
                reply = res.text.strip()
            except Exception:
                reply = PRODUCT_FALLBACK_REPLY

        tool_products = get_last_tool_products()
        if tool_products:
            products = tool_products
    else:
        logger.info(
            "  └── [ProductAgent:LLM] Generating response via Gemini Direct (model pool: %s, zero tool-calling)...",
            llm_service.get_model_pool(),
        )
        try:
            res = llm_service.generate_content(
                contents=prompt,
                config=types.GenerateContentConfig(system_instruction=PRODUCT_SYSTEM_INSTRUCTION),
            )
            reply = res.text.strip() if res and res.text else PRODUCT_FALLBACK_REPLY
        except Exception as exc:
            logger.error("[ProductAgent:LLM] direct_error type=%s", type(exc).__name__)
            reply = PRODUCT_FALLBACK_REPLY
        products = []

    fact_products = [
        *(state.get("referenced_products") or []),
        *(products or []),
    ]
    rejection = reply_rejection_reason(
        reply,
        allowed_urls=trusted_product_urls(fact_products),
    ) or product_price_rejection_reason(reply, fact_products)
    if rejection:
        logger.warning("[ProductAgent:LLM] fallback=%s", rejection)
        reply = PRODUCT_FALLBACK_REPLY

    if not is_first_turn:
        reply = strip_opening_greeting(reply)

    if not ask_contact:
        for unwanted in [
            "51 đường số 41", "phường khánh hội", "0798969040", "showroom", "hotline"
        ]:
            if unwanted in reply.lower():
                lines = reply.split("\n")
                filtered_lines = [
                    l for l in lines
                    if not any(u in l.lower() for u in ["51 đường số 41", "phường khánh hội", "0798969040"])
                ]
                reply = "\n".join(filtered_lines).strip()

    logger.info(
        "  └── [ProductAgent:Done] Response ready (%d chars, sub_intent='%s', products=%d)",
        len(reply),
        state.get("sub_intent", "general"),
        len(products),
    )

    return {
        "reply_message": reply,
        "sources": state.get("sources", []),
        "products": products,
        "suggest_sales": False,
        "suggested_options": None,
        "need_clarification": False,
        "handled_by": "product_agent",
        "focused_product": state.get("focused_product"),
        "actions": [],
    }
