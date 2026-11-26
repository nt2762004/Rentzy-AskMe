"""
Execution nodes for Support Agent sub-graph.
"""

import logging
import warnings
warnings.filterwarnings("ignore")

from typing import Any, Dict, List
from google import genai

from app.core.config import settings
from app.core.greetings import strip_opening_greeting
from app.agents.support.contact import SUPPORT_PHONE, build_call_support_action
from app.services.llm import llm_service
from app.services.agent_instructions import SUPPORT_SYSTEM_INSTRUCTION
from app.services.llm_prompt import reply_rejection_reason
from google.genai import types
from app.agents.support.state import SupportAgentState
from app.agents.support.prompts import (
    SUPPORT_FALLBACK_REPLY,
    build_support_prompt,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Node 1: Analyze Query — nhận diện sub-intent cho liên hệ & hỗ trợ CSKH
# ---------------------------------------------------------------------------
def analyze_support_query_node(state: SupportAgentState) -> Dict[str, Any]:
    """
    Rule-based sub-intent detection cho các câu hỏi CSKH, Hotline, gặp tư vấn viên.
    """
    if state.get("classification_status") == "success":
        return {"sub_intent": state.get("sub_intent") or "general"}

    # Degraded fallback only: the normal path consumes Supervisor's decision.
    msg = state["message"].lower()
    sub_intent = "general"

    if any(kw in msg for kw in ["đơn hàng", "mã đơn", "tra cứu đơn", "tình trạng đơn", "chưa nhận được đồ", "hủy đơn"]):
        sub_intent = "order_support"
    elif any(kw in msg for kw in ["khiếu nại", "rách", "hư hỏng", "lỗi đồ", "sự cố", "đổi gấp"]):
        sub_intent = "complaint"
    elif any(kw in msg for kw in ["gặp nhân viên", "tư vấn viên", "người thật", "chuyên viên", "chat trực tiếp", "nói chuyện với người", "sale", "chat với sale", "tư vấn sale"]):
        sub_intent = "human_agent"
    elif any(kw in msg for kw in ["hotline", "số điện thoại", "sđt", "gọi điện", "liên hệ hotline"]):
        sub_intent = "hotline_call"

    logger.info("[SupportAgent:SubIntent] sub_intent=%s", sub_intent)
    return {"sub_intent": sub_intent}


# ---------------------------------------------------------------------------
# Node 2: Support uses backend actions and configured contact details
# ---------------------------------------------------------------------------
def retrieve_support_knowledge_node(state: SupportAgentState) -> Dict[str, Any]:
    """Customer support does not retrieve product or order facts from Qdrant."""
    logger.info("  └── [SupportAgent:Knowledge] Backend support path -> skip Qdrant")
    return {"retrieved_chunks": [], "sources": []}


# ---------------------------------------------------------------------------
# Node 3: Generate Response — Gemini với prompt chuyên biệt Support
# ---------------------------------------------------------------------------
def generate_support_response_node(state: SupportAgentState) -> Dict[str, Any]:
    """
    Sinh câu trả lời bằng Gemini với prompt chuyên biệt của Support Agent.
    """
    if state.get("collect_evidence"):
        return {
            "reply_message": "",
            "reply_evidence": {
                "kind": "support", "sub_intent": state.get("sub_intent", "general"),
                "hotline": SUPPORT_PHONE,
                "showroom": "51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh",
                "order_lookup_available": False,
                "complaint_processed": False,
            },
            "sources": [], "suggest_sales": False, "suggested_options": None,
            "need_clarification": False, "handled_by": "support_agent",
        }
    context_str = (
        "\n".join(state["retrieved_chunks"])
        if state["retrieved_chunks"]
        else f"Rentzy hỗ trợ khách hàng qua Hotline {SUPPORT_PHONE} và Showroom tại 51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh."
    )

    is_first_turn = state.get("is_first_turn", False)
    prompt = build_support_prompt(
        context_str=context_str,
        message=state["message"],
        sub_intent=state.get("sub_intent", "general"),
        is_first_turn=is_first_turn,
        chat_history=state.get("chat_history"),
        contact_verified=bool(state.get("contact_verified")),
    )

    logger.info("  └── [SupportAgent:LLM] Generating response via Gemini (model pool: %s)...", llm_service.get_model_pool())
    try:
        res = llm_service.generate_content(
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=SUPPORT_SYSTEM_INSTRUCTION),
        )
        reply = res.text.strip()
    except Exception as exc:
        logger.error("[SupportAgent:LLM] generate_error type=%s", type(exc).__name__)
        reply = SUPPORT_FALLBACK_REPLY

    rejection = reply_rejection_reason(reply)
    if rejection:
        logger.warning("[SupportAgent:LLM] fallback=%s", rejection)
        reply = SUPPORT_FALLBACK_REPLY

    # Loại bỏ câu chào lặp lại nếu không phải lượt đầu tiên trong phiên
    if not is_first_turn:
        reply = strip_opening_greeting(reply)

    logger.info(
        "  └── [SupportAgent:Done] Response ready (%d chars, sub_intent='%s')",
        len(reply),
        state.get("sub_intent", "general"),
    )

    return {
        "reply_message": reply,
        "suggest_sales": False,
        "suggested_options": None,
        # The official support number is an explicit backend action. The UI
        # must never infer hotline controls from arbitrary phone-like text.
        "actions": [build_call_support_action()],
        "need_clarification": False,
        "handled_by": "support_agent",
    }
