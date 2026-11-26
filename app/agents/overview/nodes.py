"""
Execution nodes for Overview Agent.
Qdrant supplies policy context only; other overview answers use backend context.
"""

import logging
import re
import warnings
warnings.filterwarnings("ignore")

from typing import Any, Dict, List
from google import genai
from google.genai import types

from app.core.config import settings
from app.core.intents import is_policy_question
from app.core.greetings import strip_opening_greeting
from app.schemas.knowledge import SearchRequest, SearchFilter
from app.services.search import search_service
from app.services.llm import llm_service
from app.services.agent_instructions import OVERVIEW_SYSTEM_INSTRUCTION
from app.services.llm_prompt import reply_rejection_reason, trusted_product_urls
from app.agents.overview.state import OverviewAgentState
from app.agents.overview.prompts import (
    OVERVIEW_FALLBACK_REPLY,
    MEMBERSHIP_REGISTER_URL,
    SHOWROOM_ADDRESS,
    HOTLINE_NUMBER,
    build_overview_prompt,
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
        "gói" in msg and any(kw in msg for kw in ["nào", "bao nhiêu", "giá", "triệu", "ưu đãi", "đặc quyền", "dưới", "trên", "hơn"])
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
        search_query = f"{state['message']} quyền lợi gói hội viên Rentzy Bạn Thân Hợp Tác Thiết Kế Riêng"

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

    for item in results:
        document_title = (item.metadata.document_title or item.metadata.document_id or "Tài liệu Rentzy").replace("\n", " ").strip()[:160]
        chunks.append(f"[Tài liệu: {document_title}; đoạn: {item.chunk_id}]\n{item.content}")
        sources.append({
            "chunk_id": item.chunk_id,
            "document_id": item.metadata.document_id,
            "document_title": document_title,
            "record_id": item.metadata.record_id,
            "score": item.score,
            "source_url": item.metadata.source_url,
        })

    logger.info("  └── [OverviewAgent:Knowledge] Qdrant Universal Search: %d chunks retrieved (top_k=%d, sub_intent='%s')", len(chunks), top_k, sub_intent)
    return {"retrieved_chunks": chunks, "sources": sources}


def _strip_unsolicited_contact_info(text: str) -> str:
    """Loại bỏ dòng tự ý đưa hotline hoặc địa chỉ showroom khi người dùng không yêu cầu."""
    lines = text.split("\n")
    cleaned_lines = []
    for line in lines:
        line_clean = line.strip()
        if any(kw in line_clean.lower() for kw in ["0798969040", "51 đường số 41"]) or (
            any(kw in line_clean.lower() for kw in ["hotline", "showroom", "ghé showroom", "liên hệ hotline"])
            and not any(pkg in line_clean for pkg in ["DC2990", "DC3990", "DC6990", "DC9990"])
        ):
            continue
        cleaned_lines.append(line)
    res = "\n".join(cleaned_lines)
    return re.sub(r"\n{3,}", "\n\n", res).strip()


def _strip_membership_links(text: str) -> str:
    """Loại bỏ triệt để link membership và các câu dẫn link ở cuối câu trả lời."""
    lines = text.split("\n")
    cleaned_lines = []
    for line in lines:
        line_clean = line.strip()
        if "rentzy.vn/member-ship" in line_clean.lower():
            continue
        if re.search(r"^(?:nàng\s+có\s+thể\s+)?(?:tìm hiểu|tham khảo|xem thêm|đăng ký)\s+chi tiết[^:\n]*?:?\s*$", line_clean, re.I):
            continue
        cleaned_lines.append(line)
    res = "\n".join(cleaned_lines)
    return re.sub(r"\n{3,}", "\n\n", res).strip()


def _detect_transposed_table(headers: List[str], rows: List[List[str]]) -> bool:
    """Kiểm tra xem bảng Markdown là dạng đối chiếu theo cột (transposed) hay theo dòng."""
    entity_pattern = r"^(?:gói\s+\d+|\d+\s*m\b|\d+[.,]\d+)"
    col_entities = sum(bool(re.search(entity_pattern, h.strip(), re.I)) for h in headers[1:])
    row_entities = sum(bool(re.search(entity_pattern, r[0].strip(), re.I)) for r in rows if r)
    if col_entities > row_entities:
        return True
    if row_entities > col_entities:
        return False
    if re.search(r"^(?:hạng mục|quyền lợi|tiêu chí|đặc quyền|chỉ tiêu)", headers[0].strip(), re.I):
        return True
    return False


def format_markdown_tables_to_cards(text: str) -> str:
    """
    Tự động chuyển đổi toàn bộ bảng biểu Markdown thành Dạng Thẻ danh sách phân cấp (Card List),
    đồng thời loại bỏ các bảng/nội dung bị in lặp lại và khắc phục lỗi ngắt dòng số thứ tự cộc lốc.
    """
    if not text:
        return ""

    lines = text.split("\n")
    new_lines: List[str] = []
    i = 0
    seen_tables: set = set()

    while i < len(lines):
        line = lines[i]
        # Phát hiện bắt đầu bảng Markdown (có dòng header và dòng phân cách |---|)
        if line.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-+:?\s*\|", lines[i + 1]):
            table_lines: List[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1

            # Khử trùng lặp bảng nếu xuất hiện lại
            norm_key = "".join(c for c in "".join(table_lines) if c.isalnum()).lower()
            if norm_key in seen_tables:
                continue
            seen_tables.add(norm_key)

            if len(table_lines) >= 3:
                headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
                rows: List[List[str]] = []
                for tl in table_lines[2:]:
                    cells = [c.strip() for c in tl.strip("|").split("|")]
                    if len(cells) < len(headers):
                        cells.extend([""] * (len(headers) - len(cells)))
                    rows.append(cells[:len(headers)])

                is_trans = _detect_transposed_table(headers, rows)
                cards: List[str] = []
                if is_trans and len(headers) > 2:
                    for col_idx in range(1, len(headers)):
                        col_name = headers[col_idx]
                        card = [f"{col_idx}. **{col_name}**"]
                        for row in rows:
                            attr = row[0]
                            val = row[col_idx]
                            if val:
                                card.append(f"  - {attr}: **{val}**")
                        cards.append("\n".join(card))
                else:
                    for idx, row in enumerate(rows, 1):
                        name = row[0]
                        card = [f"{idx}. **{name}**"]
                        for col_idx in range(1, len(headers)):
                            attr = headers[col_idx]
                            val = row[col_idx]
                            if val:
                                card.append(f"  - {attr}: **{val}**")
                        cards.append("\n".join(card))

                new_lines.append("\n\n".join(cards))
        else:
            new_lines.append(line)
            i += 1

    res = "\n".join(new_lines)
    # Khắc phục lỗi số thứ tự đứng trơ trọi một dòng (VD: "1.\nCác gói..." -> "1. Các gói...")
    res = re.sub(r"(?m)^(\d+\.)\s*\n+(\*\*|[^\n\d])", r"\1 \2", res)
    # Khắc phục tiêu đề đánh số 1. ngay trước danh sách thẻ con cũng bắt đầu từ 1.
    res = re.sub(r"(?m)^(\d+\.)\s*([^\n\*:]+)\n+(\s*1\.\s+\*\*)", r"\2:\n\n\3", res)
    return re.sub(r"\n{3,}", "\n\n", res).strip()


# ---------------------------------------------------------------------------
# Node 3: Generate Response — Gemini với prompt chuyên biệt Overview
# ---------------------------------------------------------------------------
def generate_overview_response_node(state: OverviewAgentState) -> Dict[str, Any]:
    """
    Sinh câu trả lời bằng Gemini với prompt chuyên biệt của Universal Knowledge Agent.
    """
    retrieved_chunks = state.get("retrieved_chunks") or []
    sub_intent = state.get("sub_intent", "general")
    if state.get("collect_evidence"):
        backend_facts = []
        if sub_intent in {"showroom_address", "hotline_contact"}:
            backend_facts = [{"showroom_address": SHOWROOM_ADDRESS, "hotline": HOTLINE_NUMBER}]
        elif sub_intent in {"brand_intro", "business_model"}:
            backend_facts = [{"service": "Rentzy là dịch vụ cho thuê thời trang và trang phục tại TP. Hồ Chí Minh"}]
        return {
            "reply_message": "",
            "reply_evidence": {
                "kind": "overview", "sub_intent": sub_intent,
                "status": "found" if retrieved_chunks or backend_facts else "no_evidence",
                "backend_facts": backend_facts,
                "knowledge_chunks": list(retrieved_chunks),
                "sources": state.get("sources") or [],
            },
            "sources": state.get("sources") or [],
            "suggest_sales": False, "suggested_options": None,
            "need_clarification": False, "handled_by": "overview_agent",
        }
    msg_lower = state["message"].lower()

    # Nhóm cần tính xác thực cao: Chính sách, quy chế, cọc, hoàn tiền, biểu phí, hàng nhập mới
    is_policy_or_rule_query = (
        sub_intent in (
            "deposit_policy", "deposit_refund", "rental_pricing",
            "receive_and_return", "brand_import_policy", "membership_info"
        )
        or any(kw in msg_lower for kw in [
            "chính sách", "quy định", "quy chế", "điều khoản",
            "cọc", "hoàn cọc", "bảng giá", "giá thuê", "đổi trả", "bồi thường"
        ])
    )

    # Nếu hỏi về chính sách/biểu phí/cọc mà kho tri thức không có dữ liệu -> Ngắt luồng, không gọi Gemini tự bịa
    if not retrieved_chunks and is_policy_or_rule_query:
        logger.info("  └── [OverviewAgent:GroundedGuard] Không tìm thấy dữ liệu chính sách trong Qdrant -> Trả về thông báo trung thực, không hallucinate.")
        reply = (
            "Dạ hiện tại Rentzy chưa có dữ liệu chi tiết về thông tin/chính sách này trong hệ thống tri thức ạ.\n\n"
            f"Nàng có thể liên hệ trực tiếp Hotline CSKH **{HOTLINE_NUMBER}** hoặc ghé Showroom tại **{SHOWROOM_ADDRESS}** để chuyên viên tư vấn hỗ trợ chi tiết và chính xác nhất nhé!"
        )
        return {
            "reply_message": reply,
            "suggest_sales": True,
            "suggested_options": None,
            "need_clarification": False,
            "handled_by": "overview_agent",
            "sources": [],
        }

    context_str = (
        "\n".join(retrieved_chunks)
        if retrieved_chunks
        else "Rentzy là dịch vụ cho thuê trang phục dạ hội và thời trang cao cấp tại TP. Hồ Chí Minh."
    )

    is_first_turn = state.get("is_first_turn", False)
    prompt = build_overview_prompt(
        context_str=context_str,
        message=state["message"],
        sub_intent=sub_intent,
        is_first_turn=is_first_turn,
        referenced_products=state.get("referenced_products"),
        chat_history=state.get("chat_history"),
        contact_verified=bool(state.get("contact_verified")),
    )

    logger.info("  └── [OverviewAgent:LLM] Generating response via Gemini...")
    try:
        res = llm_service.generate_content(
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=OVERVIEW_SYSTEM_INSTRUCTION),
        )
        reply = res.text.strip()
    except Exception as exc:
        logger.error("[OverviewAgent:LLM] generate_error type=%s", type(exc).__name__)
        reply = OVERVIEW_FALLBACK_REPLY

    rejection = reply_rejection_reason(
        reply,
        allowed_urls=trusted_product_urls(state.get("referenced_products") or []),
    )
    if rejection:
        logger.warning("[OverviewAgent:LLM] fallback=%s", rejection)
        reply = OVERVIEW_FALLBACK_REPLY

    # Chuyển đổi bảng Markdown sang Card List và xử lý ngắt dòng/lặp bảng
    reply = format_markdown_tables_to_cards(reply)

    # Loại bỏ câu chào lặp lại nếu không phải lượt đầu tiên trong phiên
    if not is_first_turn:
        reply = strip_opening_greeting(reply)

    # Chỉ đưa Hotline / Showroom nếu người dùng có yêu cầu hoặc sub_intent yêu cầu
    sub_intent = state.get("sub_intent", "general")
    msg_lower = state["message"].lower()
    has_contact_req = any(kw in msg_lower for kw in ["ở đâu", "địa chỉ", "showroom", "cửa hàng ở đâu", "shop ở đâu", "thử đồ", "hotline", "số điện thoại", "sđt", "liên hệ", "gọi"])
    if sub_intent not in ("showroom_address", "hotline_contact") and not has_contact_req:
        reply = _strip_unsolicited_contact_info(reply)

    # Đảm bảo tên các gói luôn được in đậm / highlight nổi bật
    reply = re.sub(r"(?m)^(\d+\.\s+)(?!\*\*)(Gói\s+[^\n]+)", r"\1**\2**", reply, flags=re.I)

    if sub_intent == "membership_info":
        reply = _strip_membership_links(reply)

    logger.info(
        "  └── [OverviewAgent:Done] Response ready (%d chars, sub_intent='%s')",
        len(reply),
        state.get("sub_intent", "general"),
    )

    return {
        "reply_message": reply,
        "suggest_sales": False,
        "suggested_options": None,
        "need_clarification": False,
        "handled_by": "overview_agent",
        "sources": state.get("sources", []),
    }
