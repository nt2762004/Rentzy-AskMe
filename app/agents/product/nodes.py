"""
Execution nodes for Product Agent sub-graph.
"""

import logging
import re
import warnings
from urllib.parse import urlsplit
warnings.filterwarnings("ignore")

from typing import Any, Dict, List, Optional
from app.core.config import settings
from app.core.observability import log_agent_event
from app.core.tools import ToolCall
from app.services.llm import llm_service  # Shared instance used by the final reply writer.
from app.agents.product.state import ProductAgentState
from app.agents.product.tools import find_rentzy_products  # compatibility export
from app.agents.product.prompts import (
    VISUAL_SEARCH_UPLOAD_ACTION,
)
from app.agents.product.constraints import parse_user_constraints
from app.agents.product.vision import product_vision_analyzer
from app.services.rentzy_catalog import rentzy_catalog_service
from app.services.product_context import catalog_overview_sub_intent, catalog_size_sub_intent, normalize_text
from app.services.product_fact_response import build_product_facts

logger = logging.getLogger(__name__)

PRODUCT_FACT_FIELDS = {
    "product_overview": ("name", "brand", "category", "description", "price", "size", "detail_url"),
    "product_size": ("size",),
    "product_price": ("price",),
    "product_price_size": ("price", "size"),
    "product_rental_duration": ("rental_duration",),
}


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
    from app.services.visual_catalog_pipeline import hydrate_product_cards

    hydrate_product_cards(*groups, fetch_detail=_catalog_product_detail)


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
    cards = []
    detail_url = None
    if len(selected) == 1:
        card = dict(selected[0])
        image_url = _displayable_url(card.get("primary_image_url"))
        if not image_url:
            detail = ((state.get("tool_result") or {}).get("data") or {}).get("product") or {}
            image_url = _displayable_url(detail.get("primary_image_url"))
        if image_url:
            card["primary_image_url"] = image_url
            cards = [card]
        else:
            detail_url = _displayable_url(card.get("product_detail_url") or card.get("detail_url"))
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "product_image",
            "status": "shown" if cards else "ambiguous" if len(selected) != 1 else "unavailable",
            "product": selected[0] if len(selected) == 1 else None,
            "ambiguous_products": selected if len(selected) != 1 else [],
            "detail_url": detail_url,
        },
        "products": cards, "sources": [], "actions": [],
        "suggest_sales": False, "suggested_options": None,
        "need_clarification": len(selected) != 1, "handled_by": "product_agent",
    }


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


def _product_fact_reply(state: ProductAgentState) -> Dict[str, Any]:
    referenced = state.get("referenced_products") or []
    fields = list(PRODUCT_FACT_FIELDS.get(state.get("sub_intent"), ()))
    facts = []
    tool_result = state.get("tool_result") or {}
    detail = (tool_result.get("data") or {}).get("product")
    if referenced and isinstance(detail, dict):
        details = {str(detail.get("product_id")): detail}
    else:
        details = {str(item.get("product_id")): None for item in referenced}
    if referenced:
        facts = build_product_facts(referenced, details, fields)
        compared_size = (
            _compared_size(state.get("message") or "", state.get("chat_history") or [])
            if len(referenced) == 1 else None
        )
        if facts and len(facts) == 1 and _asks_about_other_sizes(state.get("message") or ""):
            if compared_size in facts[0].get("sizes_current", []):
                facts[0]["compared_size"] = compared_size
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "product_facts", "facts": facts,
            "status": "found" if facts else "unresolved_product",
            "requested_fields": fields if facts else [],
        },
        "sources": [], "products": [], "actions": [],
        "suggest_sales": False, "suggested_options": None,
        "need_clarification": not bool(referenced),
        "handled_by": "product_agent",
    }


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
    referenced_products: Any = None,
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

    has_reference = bool(referenced_products)

    if has_ref_keyword and (has_image_in_history or has_reference or (chat_history and len(chat_history) > 1)):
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
        log_agent_event(
            logger, "decision", "product_sub_intent_selected",
            sub_intent="image_consultation", reason="image_attached",
        )
        return {
            "sub_intent": "image_consultation",
            "need_clarification": False,
            "suggested_options": None,
        }

    if state.get("intent_detail") == "visual_search_guidance":
        log_agent_event(
            logger, "decision", "product_sub_intent_selected",
            sub_intent="visual_search_guidance", reason="classifier_result",
        )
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

    if state.get("sub_intent") in PRODUCT_FACT_FIELDS:
        return {
            "sub_intent": state["sub_intent"],
            "need_clarification": False,
            "suggested_options": None,
        }

    if state.get("referenced_products"):
        guarded_size_intent = catalog_size_sub_intent(state["message"])
        if guarded_size_intent:
            return {
                "sub_intent": guarded_size_intent,
                "need_clarification": False,
                "suggested_options": None,
            }
        guarded_overview_intent = catalog_overview_sub_intent(state["message"])
        if guarded_overview_intent:
            return {
                "sub_intent": guarded_overview_intent,
                "need_clarification": False,
                "suggested_options": None,
            }

    # Supervisor has already classified natural-language intent once. Keep
    # product provenance in backend, but do not classify the text again.
    if state.get("classification_status") == "success":
        sub_intent = state.get("sub_intent") or "general"
        if state.get("referenced_products"):
            if sub_intent not in {*PRODUCT_FACT_FIELDS, "image_inquiry"}:
                sub_intent = "image_inquiry"
            return {
                "sub_intent": sub_intent,
                "need_clarification": False,
                "suggested_options": None,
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
        }

    msg = state["message"].lower().strip()

    # 1. Kiểm tra câu hỏi tiếp nối ngữ cảnh / tham chiếu ảnh hoặc sản phẩm vừa trao đổi
    chat_hist = state.get("chat_history") or []
    if is_contextual_followup(msg, chat_history=chat_hist, referenced_products=state.get("referenced_products")):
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
            # Lazy import avoids the product package initialization cycle while
            # keeping the canonical executor as the only catalog entry point.
            from app.services.action_workflow import tool_executor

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

            tool_result = tool_executor.execute(
                state["session_id"],
                ToolCall(
                    name="search_catalog",
                    source="internal",
                    arguments={
                        "query": query_text,
                        "min_price": constraints.get("min_price"),
                        "max_price": constraints.get("max_price"),
                        "size": constraints.get("size"),
                        "category": constraints.get("category"),
                        "color": constraints.get("color"),
                        "limit": 3,
                    },
                ),
            )
            products = list(tool_result.data.get("products") or [])
            logger.info("[ProductAgent:CatalogAPI] result_count=%d", len(products))
        except Exception as exc:
            logger.warning("[ProductAgent:CatalogDB] error_type=%s", type(exc).__name__)
    else:
        if not settings.ENABLE_PRODUCT_RECOMMENDATIONS:
            log_agent_event(
                logger, "decision", "catalog_recommendations_skipped",
                reason="feature_disabled",
            )

    log_agent_event(
        logger, "tool_result", "catalog_context_loaded",
        result_status="success", products=len(products),
    )
    return {
        "retrieved_chunks": [],
        "sources": [],
        "products": products,
    }


def prepare_product_operation_node(state: ProductAgentState) -> Dict[str, Any]:
    """Build one backend-grounded operation for this Product Graph task."""

    sub_intent = state.get("sub_intent") or "general"
    if state.get("image_bytes") and settings.ENABLE_UNIFIED_VISUAL_TOOL:
        constraints = parse_user_constraints(state.get("message") or "")
        return {
            "operation_type": "visual_tool",
            "tool_call": {
                "name": "visual_catalog_search",
                "source": "internal",
                "arguments": {
                    "image_bytes": state["image_bytes"],
                    "image_mime_type": state.get("image_mime_type") or "image/jpeg",
                    "message": state.get("message") or "",
                    "constraints": constraints,
                    "limit": 4,
                },
            },
        }

    if sub_intent == "product_search" and not state.get("need_clarification"):
        constraints = parse_user_constraints(state.get("message") or "")
        arguments = {
            "query": state.get("message") or "trang phục",
            "limit": 4,
            **{
                key: constraints.get(key)
                for key in ("min_price", "max_price", "size", "color", "category")
                if constraints.get(key) is not None
            },
        }
        return {
            "operation_type": "catalog_tool",
            "tool_call": {"name": "search_catalog", "source": "internal", "arguments": arguments},
        }

    if sub_intent in PRODUCT_FACT_FIELDS:
        referenced = state.get("referenced_products") or []
        product_id = str((referenced[0] if len(referenced) == 1 else {}).get("product_id") or "")
        if not product_id.isdecimal():
            return {"operation_type": "clarification", "tool_call": None}
        return {
            "operation_type": "catalog_tool",
            "tool_call": {
                "name": "get_product_detail",
                "source": "internal",
                "arguments": {"product_id": product_id},
            },
        }

    if sub_intent == "product_image":
        referenced = state.get("referenced_products") or []
        if len(referenced) == 1 and not _displayable_url(referenced[0].get("primary_image_url")):
            product_id = str(referenced[0].get("product_id") or "")
            if product_id.isdecimal():
                return {
                    "operation_type": "catalog_tool",
                    "tool_call": {
                        "name": "get_product_detail", "source": "internal",
                        "arguments": {"product_id": product_id},
                    },
                }
    return {"operation_type": "no_tool", "tool_call": None}


def route_product_operation(state: ProductAgentState) -> str:
    return str(state.get("operation_type") or "no_tool")


def execute_product_tool_node(state: ProductAgentState) -> Dict[str, Any]:
    from app.services.action_workflow import tool_executor

    call = state.get("tool_call") or {}
    request = ToolCall(
        name=str(call.get("name") or ""),
        arguments=call.get("arguments") or {},
        source=str(call.get("source") or "internal"),
    )
    log_agent_event(
        logger, "tool", "tool_planned",
        tool=request.name, source=request.source,
        result_status="planned", call_id=request.call_id,
    )
    result = tool_executor.execute(
        state.get("session_id") or "legacy-product-node",
        request,
        grounded_product_ids={
            str(item.get("product_id") or item.get("id") or "")
            for item in state.get("referenced_products") or []
            if str(item.get("product_id") or item.get("id") or "").isdecimal()
        },
    )
    return {"tool_result": result.model_dump(mode="python")}


def build_no_tool_evidence_node(state: ProductAgentState) -> Dict[str, Any]:
    return {"tool_result": None}


def build_product_clarification_node(state: ProductAgentState) -> Dict[str, Any]:
    return {"need_clarification": True, "tool_result": None}


# ---------------------------------------------------------------------------
# Node 3: Generate Response — Gemini với prompt chuyên biệt Stylist & Product
# ---------------------------------------------------------------------------
def generate_product_response_node(state: ProductAgentState) -> Dict[str, Any]:
    """Collect product evidence and cards; the shared writer owns all prose."""
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = generate_product_response_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="product")

    sub_intent = state.get("sub_intent")
    # Compatibility for direct node callers: still use the same explicit tool
    # path as the Product Graph instead of executing business services here.
    if not state.get("operation_type") and (
        (state.get("image_bytes") and settings.ENABLE_UNIFIED_VISUAL_TOOL)
        or sub_intent in PRODUCT_FACT_FIELDS
        or sub_intent in {"product_search", "product_image"}
    ):
        prepared = prepare_product_operation_node(state)
        operation_type = prepared.get("operation_type")
        if operation_type in {"catalog_tool", "visual_tool"}:
            executed = execute_product_tool_node({**state, **prepared})
            return generate_product_response_node({**state, **prepared, **executed})
        if operation_type == "clarification":
            state = {**state, **prepared, "need_clarification": True}
        else:
            state = {**state, **prepared}
    tool_result = state.get("tool_result") or {}
    tool_data = tool_result.get("data") or {}
    if state.get("operation_type") == "visual_tool":
        products = list(tool_data.get("products") or [])
        recommendations = list(tool_data.get("recommendation_products") or [])
        raw_result_type = tool_data.get("visual_result_type")
        if raw_result_type in {"exact_match", "similar_match", "no_confident_match"}:
            visual_result_type = raw_result_type
        elif tool_result.get("status") != "success":
            visual_result_type = None
        else:
            visual_result_type = "no_confident_match"
        visual_search_issue = tool_data.get("visual_search_issue")
        if tool_result.get("status") != "success" and not visual_search_issue:
            visual_search_issue = "processing_unavailable"
        evidence = {
            "kind": "visual_search",
            "status": visual_result_type or "unavailable",
            "visual_search_issue": visual_search_issue,
            "is_fashion_image": tool_data.get("is_fashion_image"),
            "products": products,
            "recommendation_products": recommendations,
        }
        return {
            "reply_message": "", "reply_evidence": evidence,
            "reply_evidence_items": [evidence], "sources": [],
            "products": products, "recommendation_products": recommendations,
            "suggest_sales": False, "suggested_options": None,
            "need_clarification": False, "handled_by": "product_agent",
            "actions": tool_result.get("ui_actions") or [],
            "visual_result_type": visual_result_type,
            "visual_search_issue": visual_search_issue,
        }
    if state.get("operation_type") == "catalog_tool" and sub_intent == "product_search":
        products = list(tool_data.get("products") or [])
        evidence = {
            "kind": "catalog_search",
            "status": "found" if products else (
                "no_result" if tool_result.get("status") == "success" else "unavailable"
            ),
            "products": products,
        }
        return {
            "reply_message": "", "reply_evidence": evidence,
            "reply_evidence_items": [evidence], "sources": [], "products": products,
            "actions": [], "suggest_sales": False, "suggested_options": None,
            "need_clarification": False, "handled_by": "product_agent",
        }
    if sub_intent == "visual_search_guidance":
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "visual_search_guidance", "upload_available": True},
            "sources": [], "products": [], "actions": [dict(VISUAL_SEARCH_UPLOAD_ACTION)],
            "suggest_sales": False, "suggested_options": None,
            "need_clarification": False, "handled_by": "product_agent",
        }
    if sub_intent == "product_image":
        return _product_image_reply(state)
    if sub_intent == "product_history":
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "product_history", "products": state.get("referenced_products") or []},
            "sources": [], "products": [], "actions": [], "suggest_sales": False,
            "suggested_options": None, "need_clarification": False, "handled_by": "product_agent",
        }
    if sub_intent == "product_reference_ambiguous":
        return {
            "reply_message": "",
            "reply_evidence": {
                "kind": "product_reference_ambiguous",
                "candidates": state.get("ambiguous_products") or [],
            },
            "sources": [], "products": [], "actions": [], "suggest_sales": False,
            "suggested_options": None, "need_clarification": True, "handled_by": "product_agent",
        }

    if state.get("image_bytes"):
        clean_bytes = state["image_bytes"]
        user_msg = state.get("message") or ""

        log_agent_event(
            logger, "tool", "visual_catalog_retrieval_started",
            tool="visual_catalog_retrieval",
            image_kb=len(clean_bytes) // 1024,
        )

        products: List[Dict[str, Any]] = []
        recommendation_products: List[Dict[str, Any]] = []
        visual_result_type: Optional[str] = None
        visual_search_issue: Optional[str] = None
        is_fashion_image: Optional[bool] = None
        try:
            vision_result = product_vision_analyzer.analyze_image(
                image_bytes=clean_bytes,
                user_message=user_msg,
            )
            visual_result_type = vision_result.get("visual_result_type")
            visual_search_issue = vision_result.get("visual_search_issue")
            is_fashion_image = vision_result.get("is_fashion_image")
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
                    "is_coming": None,
                    "availability_status": None,
                })
            if visual_result_type is None and products:
                visual_result_type = (
                    "exact_match"
                    if products[0].get("match_type") == "exact"
                    else "similar_match"
                )
            if visual_result_type == "no_confident_match":
                products = []
                recommendation_source = "scored_visual_candidates" if visual_search_issue else "visual_candidates"
                if not raw_recommendations and not visual_search_issue and is_fashion_image is not False:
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
                        log_agent_event(
                            logger, "tool_result", "visual_recommendations_failed",
                            level=logging.WARNING,
                            tool="visual_catalog_retrieval", result_status="failed",
                            reason=type(recommendation_exc).__name__,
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
                        "is_coming": None,
                        "availability_status": None,
                    })
                log_agent_event(
                    logger, "tool_result", "visual_recommendations_loaded",
                    tool="visual_catalog_retrieval",
                    result_status="success", source=recommendation_source,
                    recommendations=len(recommendation_products),
                )
            _hydrate_display_sizes(products, recommendation_products)
        except Exception as exc:
            log_agent_event(
                logger, "tool_result", "visual_catalog_retrieval_failed",
                level=logging.ERROR, tool="visual_catalog_retrieval",
                result_status="failed", reason=type(exc).__name__,
            )
            visual_result_type = None
            visual_search_issue = "processing_unavailable"
            products = []
            recommendation_products = []

        return {
            "reply_message": "",
            "reply_evidence": {
                "kind": "visual_search", "status": visual_result_type or "unavailable",
                "visual_search_issue": visual_search_issue,
                "is_fashion_image": is_fashion_image,
                "products": products, "recommendation_products": recommendation_products,
            } if state.get("collect_evidence") else None,
            "sources": [],
            "products": products,
            "suggest_sales": False,
            "suggested_options": None,
            "need_clarification": False,
            "handled_by": "product_agent",
            "actions": [],
            "visual_result_type": visual_result_type,
            "visual_search_issue": visual_search_issue,
            "recommendation_products": recommendation_products,
        }

    if sub_intent in PRODUCT_FACT_FIELDS:
        return _product_fact_reply(state)
    if state.get("need_clarification"):
        options = state.get("suggested_options")
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "product_clarification", "options": options or []},
            "sources": [], "products": [], "suggest_sales": False,
            "suggested_options": options, "need_clarification": True,
            "handled_by": "product_agent",
        }
    products = state.get("products") or []
    referenced = state.get("referenced_products") or []
    if referenced and not products:
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "product_reference", "status": "found", "products": referenced},
            "sources": [], "products": [], "actions": [], "suggest_sales": False,
            "suggested_options": None, "need_clarification": False, "handled_by": "product_agent",
        }
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "product_search", "status": "found" if products else "no_result",
            "products": products, "referenced_products": referenced,
            "sub_intent": sub_intent or "general",
        },
        "sources": [], "products": products, "actions": [],
        "suggest_sales": False, "suggested_options": None,
        "need_clarification": False, "handled_by": "product_agent",
    }
