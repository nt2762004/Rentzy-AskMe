"""
Execution nodes for Overview Agent.
Qdrant supplies policy context only; other overview answers use backend context.
"""

import logging
import re
import warnings
warnings.filterwarnings("ignore")

from typing import Any, Dict, List
from app.core.intents import is_policy_question
from app.schemas.knowledge import SearchRequest, SearchFilter
from app.services.search import search_service
from app.agents.overview.state import OverviewAgentState
from app.agents.overview.prompts import (
    SHOWROOM_ADDRESS,
    HOTLINE_NUMBER,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Node 1: Analyze Query — nhận diện sub-intent chi tiết
# ---------------------------------------------------------------------------
def analyze_overview_query_node(state: OverviewAgentState) -> Dict[str, Any]:
    """
    Sub-intent detection cho các câu hỏi tổng quan, thương hiệu, showroom, chính sách và membership.
    """
    if state.get("classification_status") == "success":
        return {"sub_intent": state.get("sub_intent") or "general"}

    # Degraded fallback only: the normal path consumes Supervisor's decision.
    msg = state["message"].lower()
    sub_intent = "general"

    # 1. Hàng nhập mới từ hãng
    if any(kw in msg for kw in ["hàng nhập mới", "nhập mới", "gửi từ hãng", "hãng gửi", "đồ nhập mới"]):
        sub_intent = "brand_import_policy"
    # 2. Hoàn cọc
    elif any(kw in msg for kw in ["hoàn cọc", "lấy lại cọc", "trả lại cọc", "thời gian hoàn cọc", "khi nào hoàn cọc", "nhận lại cọc"]):
        sub_intent = "deposit_refund"
    # 3. Đặt cọc
    elif any(kw in msg for kw in ["đặt cọc", "tiền cọc", "cọc cccd", "phí cọc", "hủy cọc", "đổi mẫu", "hình thức cọc", "cọc"]):
        sub_intent = "deposit_policy"
    # 4. Giá thuê & thời gian thuê
    elif any(kw in msg for kw in ["giá thuê", "bảng giá", "thời gian thuê", "mấy ngày", "trễ hạn", "tính giá", "phát sinh"]):
        sub_intent = "rental_pricing"
    # 5. Giao nhận & đổi trả / giặt ủi
    elif any(kw in msg for kw in ["giao hàng", "nhận đồ", "shipper", "giặt", "giặt ủi", "thử khi nhận", "quy trình trả", "trả đồ", "bồi thường", "hư hại", "rách đồ"]):
        sub_intent = "receive_and_return"
    # 6. Gói hội viên & các gói ưu đãi
    elif any(kw in msg for kw in [
        "gói thành viên", "membership", "member-ship", "hội viên", "thành viên",
        "gói ưu đãi", "gói thuê", "gói nào", "mua gói", "các gói", "toàn bộ gói",
        "bao nhiêu gói", "gói bạn thân", "gói hợp tác", "gói thiết kế riêng", "quyền lợi gói",
        "dc2990", "dc3990", "dc6990", "dc9990"
    ]) or (
        "gói" in msg and any(kw in msg for kw in ["nào", "khác", "nữa", "bao nhiêu", "giá", "triệu", "ưu đãi", "đặc quyền", "dưới", "trên", "hơn"])
    ):
        sub_intent = "membership_info"
    # 7. Showroom & thử đồ
    elif any(kw in msg for kw in ["ở đâu", "showroom", "địa chỉ", "cửa hàng ở đâu", "shop ở đâu", "đến đâu", "thử đồ"]):
        sub_intent = "showroom_address"
    # 8. Hotline
    elif any(kw in msg for kw in ["hotline", "số điện thoại", "sđt", "liên hệ", "gọi cho"]):
        sub_intent = "hotline_contact"
    # 9. Mô hình
    elif any(kw in msg for kw in ["mô hình", "tại sao nên thuê", "thuê là sao", "tủ đồ", "hoạt động thế nào"]):
        sub_intent = "business_model"
    # 10. Giới thiệu
    elif any(kw in msg for kw in ["rentzy là gì", "giới thiệu", "rentzy là ai", "rentzy là"]):
        sub_intent = "brand_intro"

    logger.info("[OverviewAgent:SubIntent] sub_intent=%s", sub_intent)
    return {"sub_intent": sub_intent}


# ---------------------------------------------------------------------------
# Node 2: Retrieve policy knowledge from Qdrant
# ---------------------------------------------------------------------------
def retrieve_overview_knowledge_node(state: OverviewAgentState) -> Dict[str, Any]:
    """
    Truy xuất tri thức chính sách từ Qdrant (topic=None, status=active).
    Nâng top_k linh hoạt:
    - Đối với câu hỏi về Membership hoặc câu hỏi diện rộng (toàn bộ, tất cả, bao nhiêu, dưới/trên X triệu): top_k = 12.
    - Mặc định các câu hỏi chính sách/thương hiệu khác: top_k = 8.
    """
    sub_intent = state.get("sub_intent", "general")
    msg = state["message"].lower()
    if not is_policy_question(state["message"], sub_intent):
        logger.info("  └── [OverviewAgent:Knowledge] Non-policy question -> skip Qdrant")
        return {"retrieved_chunks": [], "sources": []}

    # Nâng top_k cho câu hỏi membership hoặc câu hỏi diện rộng để bao quát toàn bộ tài liệu các gói
    is_broad_query = any(kw in msg for kw in ["toàn bộ", "tất cả", "bao nhiêu", "danh sách", "liệt kê", "dưới", "trên", "từ"])
    if sub_intent == "membership_info" or is_broad_query:
        top_k = 35
    else:
        top_k = 10

    # Keep the customer's specific benefit in the query instead of diluting it
    # with unrelated prices and vouchers for every membership question.
    search_query = state["message"]
    if sub_intent == "membership_info":
        search_query = f"{state['message']} gói thành viên ưu đãi quyền lợi điều kiện Rentzy"

    search_req = SearchRequest(
        query=search_query,
        top_k=top_k,
        filter=SearchFilter(status="active", topic=None),
    )
    search_res = search_service.search_knowledge(search_req)

    chunks: List[str] = []
    sources: List[Dict[str, Any]] = []

    results = list(search_res.results)
    membership_list_question = sub_intent == "membership_info" and any(
        phrase in msg for phrase in ("các gói", "gồm", "có những", "danh sách", "liệt kê", "tổng quan", "bao nhiêu gói")
    )
    if membership_list_question:
        # Similarity search can find a summary document but miss the table in
        # another chunk. Read that document in order before asking the LLM to
        # enumerate tiers; no package names or amounts are encoded here.
        summary_ids = {
            item.metadata.document_id
            for item in results
            if item.metadata.document_id
            and item.metadata.content_type == "summary"
            and any(term in (item.metadata.topic or "").casefold() for term in ("gói", "thành viên", "membership"))
            and any(term in (item.metadata.document_title or "").casefold() for term in ("tổng hợp", "summary", "overview"))
        }
        expanded = []
        for document_id in sorted(summary_ids):
            try:
                expanded.extend(search_service.get_document_chunks(document_id))
            except Exception as exc:
                logger.warning("[OverviewAgent:Knowledge] summary_expansion_failed type=%s", type(exc).__name__)
        seen = {item.chunk_id for item in expanded}
        results = expanded + [
            item for item in results
            if item.chunk_id not in seen
            and any(term in (item.metadata.topic or "").casefold() for term in ("gói", "thành viên", "membership"))
        ]
        logger.info(
            "  └── [OverviewAgent:Knowledge] Membership coverage: summary_docs=%d expanded_chunks=%d total_chunks=%d",
            len(summary_ids), len(expanded), len(results),
        )

    from app.services.ingestion import build_rag_facts_and_sources

    chunks, sources = build_rag_facts_and_sources(results, include_doc_prefix=True)
    logger.info("  └── [OverviewAgent:Knowledge] Qdrant Universal Search: %d chunks retrieved (top_k=%d, sub_intent='%s')", len(chunks), top_k, sub_intent)
    return {"retrieved_chunks": chunks, "sources": sources}


def generate_overview_response_node(state: OverviewAgentState) -> Dict[str, Any]:
    """Provide backend and knowledge facts to the shared reply writer."""
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = generate_overview_response_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="overview")
    from app.services.consultation_flow import (
        has_recent_membership_reply,
        is_asking_other_membership_options,
    )

    chunks = list(state.get("retrieved_chunks") or [])
    sub_intent = state.get("sub_intent", "general")
    backend_facts = []
    if sub_intent in {"showroom_address", "hotline_contact"}:
        backend_facts = [{"showroom_address": SHOWROOM_ADDRESS, "hotline": HOTLINE_NUMBER}]
    elif sub_intent in {"brand_intro", "business_model"}:
        backend_facts = [{"service": "Rentzy là dịch vụ cho thuê thời trang và trang phục tại TP. Hồ Chí Minh"}]

    asking_other_options = (
        sub_intent == "membership_info"
        and is_asking_other_membership_options(str(state.get("message") or ""))
    )
    reply_evidence: Dict[str, Any] = {
        "kind": "overview", "sub_intent": sub_intent,
        "status": "found" if chunks or backend_facts else "no_evidence",
        "backend_facts": backend_facts, "knowledge_chunks": chunks,
        "referenced_products": list(state.get("referenced_products") or []),
        "sources": state.get("sources") or [],
    }
    if asking_other_options:
        history = state.get("chat_history")
        if not history and state.get("session_id"):
            try:
                from app.services.session import session_service

                history = session_service.get_session(state["session_id"]).messages
            except Exception:
                history = []
        reply_evidence["asking_other_options"] = True
        reply_evidence["other_packages_available"] = False
        reply_evidence["already_answered_recently"] = has_recent_membership_reply(history)

    return {
        "reply_message": "",
        "reply_evidence": reply_evidence,
        "sources": state.get("sources") or [], "suggest_sales": False,
        "suggested_options": None, "need_clarification": False,
        "handled_by": "overview_agent",
    }
