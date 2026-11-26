"""
Execution nodes for Support Agent sub-graph.
"""

import logging
import warnings
warnings.filterwarnings("ignore")

from typing import Any, Dict, List
from app.agents.support.contact import SUPPORT_PHONE
from app.agents.support.state import SupportAgentState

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
    """Provide support facts to the shared reply writer."""
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = generate_support_response_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="support")
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "support", "sub_intent": state.get("sub_intent", "general"),
            "hotline": SUPPORT_PHONE,
            "showroom": "51 ???ng s? 41, ph??ng Kh?nh H?i, TP. H? Ch? Minh",
            "order_lookup_available": False, "complaint_processed": False,
        },
        "sources": [], "suggest_sales": False, "suggested_options": None,
        "need_clarification": False, "handled_by": "support_agent",
    }
