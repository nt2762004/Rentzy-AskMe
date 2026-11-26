import logging
import re
import warnings
warnings.filterwarnings("ignore")

from typing import Dict, Any, List, Optional, TypedDict
from langgraph.graph import StateGraph, END
from google.genai import types

from app.core.intents import INTENT_CATALOG, IntentEnum, INTENT_TO_TOPIC_MAP, is_policy_question
from app.core.contact_policy import is_direct_support_request
from app.core.greetings import (
    is_simple_greeting,
    strip_opening_greeting,
    FAST_REPLY_GREETING_MESSAGE,
    FAST_REPLY_CONTINUATION_GREETING_MESSAGE,
    FAST_REPLY_SUGGESTED_OPTIONS,
)
from app.services.classifier import IntentClassificationResult, intent_classifier
from app.services.session import session_service
from app.core.pii import sanitize_chat_history_for_llm
from app.services.search import search_service
from app.services.llm import llm_service
from app.services.agent_instructions import GENERAL_SYSTEM_INSTRUCTION
from app.services.reply_evidence import action_result_evidence
from app.services.llm_prompt import build_agent_contents, prepare_history, redact_profile_values, reply_rejection_reason, trusted_product_urls
from app.core.actions import ActionRequest
from app.services.action_workflow import action_workflow_service
from app.schemas.knowledge import SearchRequest, SearchFilter

# Sub-agents (4-Core Architecture)
from app.agents import overview, product, booking, support
from app.services.product_context import (
    _all_products,
    catalog_price_sub_intent,
    catalog_rental_duration_sub_intent,
    catalog_size_sub_intent,
    is_product_history_request,
    is_product_image_request,
    normalize_text,
    requested_product_count,
    resolve_product_references,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# AgentState — shared state across all nodes
# ---------------------------------------------------------------------------
class AgentState(TypedDict):
    session_id: str
    message: str
    chat_history: List[Dict[str, str]]
    intent: str
    intent_title: str
    confidence: float
    need_clarification: bool
    suggest_sales: bool
    suggested_options: Optional[List[str]]
    reply_message: str
    fallback_count: int
    sources: Optional[List[Dict[str, Any]]]
    products: Optional[List[Dict[str, Any]]]
    handled_by: Optional[str]
    is_first_turn: Optional[bool]
    is_greeting: Optional[bool]
    secondary_intents: Optional[List[str]]
    is_compound: Optional[bool]
    product_contexts: Optional[List[Dict[str, Any]]]
    product_request_events: Optional[List[Dict[str, Any]]]
    referenced_products: Optional[List[Dict[str, Any]]]
    ambiguous_products: Optional[List[Dict[str, Any]]]
    intent_detail: Optional[str]
    sub_intent: Optional[str]
    actions: Optional[List[Dict[str, Any]]]
    classification_status: Optional[str]
    classification_failure_reason: Optional[str]
    action_name: Optional[str]
    action_arguments: Optional[Dict[str, Any]]
    require_contact_info: Optional[bool]
    offer_contact: Optional[bool]
    clarification_prompt: Optional[str]
    visual_result_type: Optional[str]
    recommendation_products: Optional[List[Dict[str, Any]]]
    reference_reason: Optional[str]
    fact_followup_sub_intent: Optional[str]
    product_history_request: Optional[bool]
    contact_verified: Optional[bool]
    collect_evidence: Optional[bool]
    reply_evidence: Optional[Dict[str, Any]]


# ---------------------------------------------------------------------------
# Node 0: Preprocess Input (Check Greeting & First Turn)
# ---------------------------------------------------------------------------
def preprocess_input_node(state: AgentState) -> Dict[str, Any]:
    """
    Tiền xử lý tin nhắn:
    - Đọc chat history từ session store
    - Xác định lượt đầu tiên (is_first_turn): True nếu chưa có câu trả lời nào của assistant trong session
    - Kiểm tra xem có phải câu chào hỏi đơn giản (is_greeting) để áp dụng Fast Reply không cần gọi LLM
    - Nạp toàn bộ nhóm sản phẩm và sự kiện tham chiếu từ session
    """
    session = session_service.get_session(state["session_id"])
    chat_history_dicts = prepare_history(
        sanitize_chat_history_for_llm(session.messages),
        profile=session.user_profile,
    )
    
    # Do widget luôn có câu chào đầu tiên (Welcome bubble), nên các lượt sau mặc định không còn là first turn
    is_first_turn = False
    is_greeting = is_simple_greeting(state["message"])
    resolution = resolve_product_references(
        state["message"],
        session.product_contexts,
        product_request_events=session.product_request_events,
    )
    referenced_products = list(resolution.referenced_products)
    ambiguous_products = list(resolution.ambiguous_products)
    count = requested_product_count(state["message"])
    history_request = is_product_history_request(state["message"])
    if history_request:
        referenced_products = _all_products(session.product_contexts)
        ambiguous_products = []
        resolution_reason = "displayed_history"
    elif count is not None and not referenced_products and not ambiguous_products:
        displayed = _all_products(session.product_contexts)
        if count == len(displayed):
            referenced_products = displayed
            resolution_reason = "displayed_count"
        else:
            resolution_reason = "unresolved_count"
    else:
        resolution_reason = resolution.reason
    normalized_message = normalize_text(state["message"])
    last_fact = session.last_product_fact_request or {}
    correction = (
        bool(referenced_products or ambiguous_products)
        and bool(last_fact.get("sub_intent"))
        and not is_product_image_request(state["message"])
        and not catalog_size_sub_intent(state["message"])
        and not is_policy_question(state["message"])
        and not any(token in normalized_message.split() for token in ("gia", "tien", "thue", "dat", "muon", "tu", "van"))
        and (
            normalized_message.endswith(" co")
            or "khong phai" in normalized_message
            or "y toi" in normalized_message
            or "nham" in normalized_message
            or bool(re.match(r"^(?:mau|vay|dam|san pham)\s+(?:dau|thu|so|co ma|ma)\b", normalized_message))
        )
    )
    if referenced_products:
        logger.info(
            "[ProductContext:Resolved] Products=%s Reason=%s",
            [item.get("product_id") or item.get("name") for item in referenced_products],
            resolution_reason,
        )
    elif ambiguous_products:
        logger.info(
            "[ProductContext:Ambiguous] Candidates=%s",
            [item.get("product_id") or item.get("name") for item in ambiguous_products],
        )

    safe_preview = redact_profile_values(state["message"], session.user_profile)
    safe_preview = " ".join(safe_preview.split())[:180]
    logger.info(
        "\n============================================================\n"
        "[Supervisor:Inbound] Session=%s | MessageLength=%d | MessagePreview=%r | FirstTurn=%s | FastGreeting=%s",
        state["session_id"],
        len(state["message"]),
        safe_preview,
        is_first_turn,
        is_greeting,
    )

    return {
        "chat_history": chat_history_dicts,
        "contact_verified": session.has_contact_info,
        "is_first_turn": is_first_turn,
        "is_greeting": is_greeting,
        "product_contexts": session.product_contexts,
        "product_request_events": session.product_request_events,
        "referenced_products": referenced_products,
        "ambiguous_products": ambiguous_products,
        "reference_reason": resolution_reason,
        "fact_followup_sub_intent": last_fact.get("sub_intent") if correction else None,
        "product_history_request": history_request,
    }


# ---------------------------------------------------------------------------
# Node 0b: Fast Reply Greeting (Zero LLM / Instant response < 5ms)
# ---------------------------------------------------------------------------
def fast_reply_greeting_node(state: AgentState) -> Dict[str, Any]:
    """
    Cơ chế phản hồi nhanh trực tiếp cho các câu chào đơn giản (hello, xin chào, alo...)
    mà KHÔNG cần gọi LLM (Gemini Classifier hay Agent), tối ưu độ trễ và tiết kiệm quota.
    """
    session_service.reset_fallback_count(state["session_id"])
    is_first = state.get("is_first_turn", False)
    if state.get("collect_evidence"):
        return {
            "intent": IntentEnum.RENTZY_OVERVIEW.value,
            "reply_message": "",
            "reply_evidence": {"kind": "greeting", "first_turn": bool(is_first)},
            "handled_by": "fast_reply_greeting",
        }
    reply = FAST_REPLY_GREETING_MESSAGE if is_first else FAST_REPLY_CONTINUATION_GREETING_MESSAGE

    logger.info("[Supervisor:FastReply] Phản hồi trực tiếp câu chào (FirstTurn=%s, Zero LLM)", is_first)

    return {
        "intent": IntentEnum.RENTZY_OVERVIEW.value,
        "intent_title": "Chào hỏi & Giới thiệu",
        "confidence": 1.0,
        "need_clarification": False,
        "suggest_sales": False,
        "suggested_options": None,
        "reply_message": reply,
        "fallback_count": 0,
        "sources": [],
        "handled_by": "fast_reply_greeting",
    }


# ---------------------------------------------------------------------------
# Node 1: Classify Intent
# ---------------------------------------------------------------------------
def classify_intent_node(state: AgentState) -> Dict[str, Any]:
    """Phân loại ý định của tin nhắn người dùng."""
    session = session_service.get_session(state["session_id"])
    chat_history_dicts = state.get("chat_history") or [m.model_dump() for m in session.messages]

    visual_groups = [
        context for context in session.product_contexts
        if context.get("source") in {"visual_search", "visual_recommendation"}
        and context.get("products")
    ]
    classifier_context = {
        "has_visual_result": bool(session.visual_searches and visual_groups),
        "latest_visual_product_count": len(visual_groups[-1]["products"]) if visual_groups else 0,
        "latest_product_context_source": session.product_contexts[-1].get("source") if session.product_contexts else None,
        "has_contact_info": session.has_contact_info,
    }
    classifier_history = chat_history_dicts + [{
        "role": "backend_context",
        "content": str(classifier_context),
        "context": classifier_context,
    }]
    guarded_duration_intent = catalog_rental_duration_sub_intent(state["message"]) if session.product_contexts else None
    guarded_size_intent = catalog_size_sub_intent(state["message"]) if not guarded_duration_intent else None
    guarded_price_intent = catalog_price_sub_intent(state["message"]) if session.product_contexts else None
    image_request = is_product_image_request(state["message"]) and bool(session.product_contexts)
    inherited_fact_intent = state.get("fact_followup_sub_intent")
    if image_request or guarded_duration_intent or guarded_size_intent or guarded_price_intent or inherited_fact_intent or state.get("product_history_request"):
        selected_sub_intent = (
            "product_image" if image_request else
            "product_history" if state.get("product_history_request") else
            guarded_duration_intent or guarded_size_intent or guarded_price_intent or inherited_fact_intent
        )
        result = IntentClassificationResult(
            intent="product",
            sub_intent=selected_sub_intent,
            confidence=1.0,
            need_clarification=False,
            classification_status="heuristic",
            reasoning="Backend recognized a question about displayed products",
        )
        logger.info("[Supervisor:CatalogFactGuard] SubIntent=%s Session=%s", result.sub_intent, state["session_id"])
    else:
        result = intent_classifier.classify(
            state["message"], chat_history=classifier_history,
        )
    intent_info = INTENT_CATALOG.get(result.intent, {})
    intent_title = intent_info.get("title", "Không xác định")

    logger.info(
        "[Supervisor:Classifier] Intent: %s ('%s') | Confidence: %.2f | Clarification: %s | Status: %s",
        result.intent,
        intent_title,
        result.confidence,
        result.need_clarification,
        result.classification_status,
    )

    if result.classification_status != "service_unavailable":
        session.current_intent = result.intent
        session_service.save_session(session)
        if result.classification_status == "heuristic" and result.failure_reason:
            logger.warning(
                "[Supervisor:ClassifierDegraded] Session=%s Source=heuristic Reason=%s",
                state["session_id"],
                result.failure_reason,
            )
    else:
        logger.warning(
            "[Supervisor:ClassifierUnavailable] Session=%s Reason=%s",
            state["session_id"],
            result.failure_reason,
        )

    from app.services.visual_contact_interest import is_product_detail_request, is_standalone_interest, visual_interest_product
    from app.services.consultation_flow import consultation_decision

    action_name = result.action_name
    action_arguments = result.action_arguments
    normalized_consultation = normalize_text(state["message"])
    asks_for_consultation = "tu van" in normalized_consultation or "lien he" in normalized_consultation
    consultation_request = (
        is_direct_support_request(state["message"])
        or (consultation_decision(state["message"]) == "accepted"
            and is_standalone_interest(state["message"]))
        or (action_name in {"offer_visual_contact", "request_consultation"}
            and asks_for_consultation and is_standalone_interest(state["message"]))
    )
    if consultation_request:
        action_name = "request_consultation"
    catalog_fact_intent = not consultation_request and result.intent == "product" and result.sub_intent in {
        "product_size", "product_price_size", "product_price", "product_rental_duration",
    }
    fact_references = list(state.get("referenced_products") or [])
    fact_ambiguous = list(state.get("ambiguous_products") or [])
    if catalog_fact_intent:
        # The LLM identifies the question; the backend resolves only products
        # already displayed in this session, never a name or ID invented by it.
        action_name = None
        result.need_clarification = False
        if not fact_references and not fact_ambiguous and not str(state.get("reference_reason") or "").startswith("unresolved_"):
            implied = resolve_product_references(
                "mẫu đó", session.product_contexts,
                product_request_events=session.product_request_events,
            )
            fact_references = list(implied.referenced_products)
            fact_ambiguous = list(implied.ambiguous_products)
        session_service.set_last_product_fact_request(state["session_id"], result.sub_intent)
    image_references = list(state.get("referenced_products") or [])
    image_ambiguous = list(state.get("ambiguous_products") or [])
    if image_request and not image_references and not image_ambiguous:
        if not str(state.get("reference_reason") or "").startswith("unresolved_"):
            displayed = _all_products(session.product_contexts)
            if len(displayed) == 1:
                image_references = displayed
            elif displayed:
                image_ambiguous = displayed
    pending_ids = set(session.pending_visual_selection)
    resolved_ids = {
        str(item.get("product_id") or item.get("id") or "")
        for item in state.get("referenced_products") or []
    }
    if (not catalog_fact_intent and pending_ids and len(resolved_ids) == 1 and resolved_ids <= pending_ids
            and not is_product_detail_request(state["message"])
            and result.classification_status == "success"):
        # The previous turn already established the consultation intent. A
        # product-only reply completes that selection without another LLM guess.
        action_name = "offer_visual_contact"
    interested_product = (
        visual_interest_product(session, state["message"], intent_confirmed=True)
        if result.classification_status == "success"
        and not result.is_compound
        and action_name in {"offer_visual_contact", "request_consultation"}
        else None
    )
    if action_name in {"offer_visual_contact", "request_consultation"} and interested_product is None and not consultation_request:
        action_name = None
        if classifier_context["has_visual_result"] and not session.has_contact_info:
            latest_visual = visual_groups[-1]["products"]
            candidate_ids = [
                str(item.get("product_id") or item.get("id") or "")
                for item in latest_visual
            ]
            session_service.set_pending_visual_selection(state["session_id"], candidate_ids)
            logger.info(
                "[VisualContact:SelectionPending] Session=%s Candidates=%d",
                state["session_id"], len(candidate_ids),
            )
        if not is_product_detail_request(state["message"]):
            result.need_clarification = True
            result.suggested_options = None
            clarification_prompt = (
                "Nàng muốn tư vấn mẫu nào trong các mẫu vừa hiện ạ?"
                if classifier_context["has_visual_result"]
                else "Nàng muốn tư vấn mẫu nào ạ? Nàng có thể gửi ảnh mẫu để Rentzy xem giúp nhé."
            )
        else:
            clarification_prompt = None
    elif interested_product is not None:
        if pending_ids:
            session_service.set_pending_visual_selection(state["session_id"], [])
        action_name = "offer_visual_contact"
        action_arguments = {"message": state["message"], "intent_confirmed": True}
        clarification_prompt = None
    elif consultation_request:
        # A human consultation needs no visual result or single product. Keep
        # product association optional; the transcript remains available for handoff.
        action_name = "request_consultation"
        action_arguments = {}
        clarification_prompt = None
    else:
        if pending_ids and result.intent != "product":
            session_service.set_pending_visual_selection(state["session_id"], [])
        clarification_prompt = None

    logger.info(
        "[Supervisor:Decision] Intent=%s SubIntent=%s ProposedAction=%s Action=%s Source=%s VisualContext=%s",
        result.intent, result.sub_intent, result.action_name, action_name,
        result.classification_status, classifier_context["has_visual_result"],
    )

    return {
        "intent": result.intent,
        "secondary_intents": result.secondary_intents,
        "is_compound": result.is_compound,
        "intent_title": intent_title,
        "confidence": result.confidence,
        "need_clarification": result.need_clarification,
        "suggested_options": result.suggested_options,
        "intent_detail": result.intent_detail,
        "sub_intent": result.sub_intent,
        "fallback_count": session.fallback_count,
        "classification_status": result.classification_status,
        "classification_failure_reason": result.failure_reason,
        "action_name": action_name,
        "action_arguments": action_arguments,
        "clarification_prompt": clarification_prompt,
        "referenced_products": fact_references if catalog_fact_intent else image_references,
        "ambiguous_products": fact_ambiguous if catalog_fact_intent else image_ambiguous,
        "reference_reason": state.get("reference_reason"),
    }


# ---------------------------------------------------------------------------
# Node 1b: Execute a structured backend action selected by LLM/fallback
# ---------------------------------------------------------------------------
def action_workflow_node(state: AgentState) -> Dict[str, Any]:
    action_name = str(state.get("action_name") or "")
    source = (
        "heuristic"
        if state.get("classification_status") == "heuristic"
        else "llm"
    )
    result = action_workflow_service.execute(
        state["session_id"],
        ActionRequest(
            name=action_name,
            arguments=state.get("action_arguments") or {},
            source=source,
            confidence=state.get("confidence"),
        ),
    )
    return {
        "intent": action_workflow_service.intent_for(action_name),
        "confidence": state.get("confidence", 1.0),
        "reply_message": "" if state.get("collect_evidence") else result.reply_message,
        "reply_evidence": action_result_evidence(action_name, result) if state.get("collect_evidence") else None,
        "actions": result.actions,
        "need_clarification": False,
        "require_contact_info": result.status == "requires_information",
        # Contact-channel controls are explicit structured actions. Never infer
        # a Zalo button from a consultation or hotline request.
        "suggest_sales": False,
        "suggested_options": None,
        "handled_by": "action_workflow",
        "offer_contact": result.status == "success" and result.data.get("offer_contact") is True,
        "referenced_products": [result.data["product"]] if result.data.get("product") else state.get("referenced_products"),
    }


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Node 2a: Overview Agent Node (Universal Knowledge Agent — Qdrant)
# ---------------------------------------------------------------------------
def overview_agent_node(state: AgentState) -> Dict[str, Any]:
    """
    Uỷ quyền cho Overview Agent (Universal Knowledge: Thương hiệu, Showroom, Chính sách cọc/thuê/đổi trả/hàng nhập mới, Membership).
    """
    session_service.reset_fallback_count(state["session_id"])
    logger.info("[Supervisor:Delegate] Chuyen giao sang [OverviewAgent] (Universal Knowledge)")
    output = overview.run(state)
    output["handled_by"] = "overview_agent"
    return output


# ---------------------------------------------------------------------------
# Node 2b: Product Agent Node (Visual & Catalog Product Stylist)
# ---------------------------------------------------------------------------
def product_agent_node(state: AgentState) -> Dict[str, Any]:
    """
    Uỷ quyền cho Product Agent (Tìm kiếm trang phục, báo giá sản phẩm, visual search).
    """
    session_service.reset_fallback_count(state["session_id"])
    logger.info("[Supervisor:Delegate] Chuyen giao sang [ProductAgent]")
    output = product.run(state)
    output["handled_by"] = "product_agent"
    contextual_products = (
        [{**item, "display_kind": "matched"} for item in output.get("products") or []]
        + [{**item, "display_kind": "recommendation"} for item in output.get("recommendation_products") or []]
    )
    if contextual_products and not state.get("ambiguous_products") and state.get("sub_intent") != "product_image":
        session_service.add_product_context(
            state["session_id"],
            contextual_products,
            source="text_product_search",
        )
    return output


# ---------------------------------------------------------------------------
# Node 2c: Booking Agent Node (Booking & Membership Enrollment — Upcoming)
# ---------------------------------------------------------------------------
def booking_agent_node(state: AgentState) -> Dict[str, Any]:
    """
    Uỷ quyền cho Booking Agent (Đặt lịch thuê đồ hoặc Đăng ký gói Membership).
    """
    session_service.reset_fallback_count(state["session_id"])
    logger.info("[Supervisor:Delegate] Chuyen giao sang [BookingAgent] (Upcoming)")
    output = booking.run(state)
    output["handled_by"] = "booking_agent"
    return output


# ---------------------------------------------------------------------------
# Node 2d: Support Agent Node (Customer Care & Hotline)
# ---------------------------------------------------------------------------
def support_agent_node(state: AgentState) -> Dict[str, Any]:
    """
    Uỷ quyền cho Support Agent (CSKH, hotline, khiếu nại, gặp tư vấn viên).
    """
    session_service.reset_fallback_count(state["session_id"])
    logger.info("[Supervisor:Delegate] Chuyen giao sang [SupportAgent]")
    output = support.run(state)
    output["handled_by"] = "support_agent"
    return output






# ---------------------------------------------------------------------------
# Node 2b: Retrieve Knowledge (generic — cho các intent active khác)
# ---------------------------------------------------------------------------
def retrieve_knowledge_node(state: AgentState) -> Dict[str, Any]:
    """Use the knowledge index only for policy questions."""
    session_service.reset_fallback_count(state["session_id"])

    all_intents = [state["intent"]] + (state.get("secondary_intents") or [])
    if IntentEnum.PRODUCT.value in all_intents or not is_policy_question(
        state["message"], state.get("sub_intent"),
    ):
        logger.warning("[Supervisor:Knowledge] Non-policy/product query reached policy node; skip Qdrant")
        return {
            "reply_message": "Mình chưa có thông tin xác thực để trả lời chính xác câu hỏi này ạ.",
            "reply_evidence": {"kind": "knowledge", "status": "not_applicable", "facts": []} if state.get("collect_evidence") else None,
            "sources": [], "fallback_count": 0, "suggest_sales": False,
            "suggested_options": None, "handled_by": "supervisor_no_data",
        }

    is_compound = state.get("is_compound", False)
    topic_filter = None if is_compound else INTENT_TO_TOPIC_MAP.get(state["intent"], state["intent"])
    if topic_filter == "fallback":
        topic_filter = None

    search_req = SearchRequest(
        query=state["message"],
        top_k=4 if is_compound else 3,
        filter=SearchFilter(status="active", topic=topic_filter),
    )
    search_res = search_service.search_knowledge(search_req)

    if search_res.total_results == 0 and topic_filter:
        search_req.filter.topic = None
        search_res = search_service.search_knowledge(search_req)

    if search_res.total_results == 0:
        return {
            "reply_message": (
                "Dạ hiện tại Rentzy chưa có dữ liệu chi tiết về thông tin này trong hệ thống tri thức ạ.\n\n"
                "Nàng có thể liên hệ trực tiếp Hotline CSKH **0798969040** hoặc ghé Showroom tại **51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh** để chuyên viên tư vấn hỗ trợ chi tiết nhé!"
            ),
            "sources": [],
            "reply_evidence": {"kind": "knowledge", "status": "no_evidence", "facts": []} if state.get("collect_evidence") else None,
            "fallback_count": 0,
            "suggest_sales": True,
            "suggested_options": None,
            "handled_by": "supervisor_no_data",
        }

    context_texts: List[str] = []
    sources: List[Dict[str, Any]] = []
    for item in search_res.results:
        context_texts.append(f"- {item.content}")
        sources.append({
            "chunk_id": item.chunk_id,
            "document_id": item.metadata.document_id,
            "record_id": item.metadata.record_id,
            "score": item.score,
            "source_url": item.metadata.source_url,
        })

    if state.get("collect_evidence"):
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "knowledge", "status": "found", "facts": context_texts, "sources": sources},
            "sources": sources, "fallback_count": 0, "suggest_sales": False,
            "suggested_options": None, "handled_by": "general_knowledge_agent",
        }

    is_first_turn = state.get("is_first_turn", False)
    prompt = build_agent_contents(
        question=state["message"],
        sub_intent="compound" if is_compound else "general",
        history=state.get("chat_history"),
        retrieved=context_texts,
        products=state.get("referenced_products"),
        contact_verified=bool(state.get("contact_verified")),
    )

    try:
        res = llm_service.generate_content(
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=GENERAL_SYSTEM_INSTRUCTION),
        )
        reply = res.text.strip()
    except Exception as e:
        logger.error("[GeneralKnowledge] generate_error type=%s", type(e).__name__)
        reply = "Dạ hiện mình chưa thể xác nhận thông tin này. Nàng vui lòng hỏi lại giúp mình ạ."

    rejection = reply_rejection_reason(reply, allowed_urls=trusted_product_urls(state.get("referenced_products")))
    if rejection:
        logger.warning("[GeneralKnowledge] fallback=%s", rejection)
        reply = "Dạ hiện mình chưa thể xác nhận thông tin này. Nàng vui lòng hỏi lại giúp mình ạ."

    if not is_first_turn:
        reply = strip_opening_greeting(reply)

    logger.info("[Supervisor:Worker] Xử lý câu hỏi qua [GeneralKnowledgeNode]")
    return {
        "reply_message": reply,
        "sources": sources,
        "fallback_count": 0,
        "suggest_sales": False,
        "suggested_options": None,
        "handled_by": "general_knowledge_agent",
    }


# ---------------------------------------------------------------------------
# Node 3: Ask Clarification
# ---------------------------------------------------------------------------
def ask_clarification_node(state: AgentState) -> Dict[str, Any]:
    """Sinh câu hỏi làm rõ nhu cầu khi yêu cầu mơ hồ hoặc có nhiều ý định."""
    logger.info("[Supervisor:Worker] Yêu cầu mơ hồ -> Kích hoạt [ClarificationNode]")
    if state.get("collect_evidence"):
        return {"reply_message": "", "reply_evidence": {
            "kind": "clarification", "reason": "ambiguous_request",
            "options": state.get("suggested_options") or [],
        }, "need_clarification": True, "suggest_sales": False,
            "suggested_options": state.get("suggested_options"), "handled_by": "supervisor_clarification"}
    if state.get("clarification_prompt"):
        return {
            "reply_message": state["clarification_prompt"],
            "need_clarification": True,
            "suggest_sales": False,
            "suggested_options": None,
            "handled_by": "supervisor_clarification",
        }
    options = state.get("suggested_options") or [
        "Giới thiệu Rentzy",
        "Gói thành viên",
        "Liên hệ hỗ trợ",
    ]
    reply = (
        "Dạ Rentzy nhận thấy câu hỏi của Nàng có thể liên quan đến nhiều nội dung. "
        "Nàng vui lòng chọn hoặc làm rõ nhu cầu cụ thể bên dưới để Rentzy hỗ trợ ngay nhé:"
    )
    return {
        "reply_message": reply,
        "need_clarification": True,
        "suggest_sales": False,
        "suggested_options": options,
        "handled_by": "supervisor_clarification",
    }


# ---------------------------------------------------------------------------
# Node 4: Handle Fallback
# ---------------------------------------------------------------------------
def handle_fallback_node(state: AgentState) -> Dict[str, Any]:
    """Xử lý khi độ tin cậy thấp hoặc không hiểu nhu cầu."""
    current_count = session_service.increment_fallback_count(state["session_id"])
    logger.info("[Supervisor:Worker] Độ tin cậy thấp -> [FallbackNode] (lần %d)", current_count)
    if state.get("collect_evidence"):
        return {"reply_message": "", "reply_evidence": {
            "kind": "clarification", "reason": "low_confidence", "attempts": current_count,
        }, "suggest_sales": current_count >= 2, "fallback_count": current_count,
            "suggested_options": None, "handled_by": "supervisor_fallback"}

    if current_count >= 2:
        reply = (
            "Dạ Rentzy chưa hiểu chính xác ý của Nàng. Để hỗ trợ nhanh nhất, Nàng có thể kết nối với chuyên viên tư vấn qua:\n\n"
            "- Hotline tư vấn: 0798969040\n"
            "- Địa chỉ Showroom: 51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh"
        )
        return {"reply_message": reply, "suggest_sales": True, "fallback_count": current_count, "suggested_options": None, "handled_by": "supervisor_fallback"}

    reply = (
        "Dạ Rentzy chưa hiểu rõ câu hỏi này của Nàng lắm. "
        "Nàng có thể hỏi lại ngắn gọn hơn hoặc cho Rentzy biết Nàng đang cần hỗ trợ về "
        "dịch vụ thuê đồ, gói thành viên hay chính sách nào được không ạ?"
    )
    return {"reply_message": reply, "suggest_sales": False, "fallback_count": current_count, "suggested_options": None, "handled_by": "supervisor_fallback"}


# ---------------------------------------------------------------------------
# Node 5: Contact Sales
# ---------------------------------------------------------------------------
def contact_sales_node(state: AgentState) -> Dict[str, Any]:
    """Xử lý Intent Liên hệ Sales."""
    session_service.reset_fallback_count(state["session_id"])
    logger.info("[Supervisor:Worker] Yêu cầu liên hệ -> [ContactSalesNode]")
    if state.get("collect_evidence"):
        return {"reply_message": "", "reply_evidence": {
            "kind": "support_channels", "hotline": "0798969040",
            "showroom": "51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh",
        }, "suggest_sales": True, "fallback_count": 0,
            "suggested_options": None, "handled_by": "support_sales_agent"}
    reply = (
        "Dạ Nàng! Để được tư vấn trực tiếp từ đội ngũ Rentzy, Nàng có thể liên hệ qua:\n\n"
        "- Hotline CSKH & Sales: 0798969040\n"
        "- Địa chỉ Showroom: 51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh"
    )
    return {"reply_message": reply, "suggest_sales": True, "fallback_count": 0, "suggested_options": None, "handled_by": "support_sales_agent"}


# ---------------------------------------------------------------------------
# Node 6: Out of Scope
# ---------------------------------------------------------------------------
def out_of_scope_node(state: AgentState) -> Dict[str, Any]:
    """Xử lý các câu hỏi ngoài phạm vi."""
    current_count = session_service.increment_fallback_count(state["session_id"])
    logger.info("[Supervisor:Worker] Ngoài phạm vi -> [OutOfScopeGuardrail] (lần %d)", current_count)
    if state.get("collect_evidence"):
        return {"reply_message": "", "reply_evidence": {
            "kind": "out_of_scope", "supported_topics": ["sản phẩm", "dịch vụ thuê", "chính sách Rentzy"],
        }, "suggest_sales": current_count >= 2, "fallback_count": current_count,
            "suggested_options": None, "handled_by": "supervisor_guardrail"}

    if current_count >= 2:
        reply = (
            "Dạ Rentzy nhận thấy câu hỏi của Nàng nằm ngoài phạm vi tự động của hệ thống. "
            "Nàng có thể liên hệ trực tiếp với chuyên viên tư vấn qua:\n\n"
            "- Hotline tư vấn: 0798969040\n"
            "- Địa chỉ Showroom: 51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh"
        )
        return {"reply_message": reply, "suggest_sales": True, "fallback_count": current_count, "suggested_options": None, "handled_by": "supervisor_guardrail"}

    reply = (
        "Dạ Rentzy là tủ đồ thời trang cho thuê, hiện tại mình chỉ hỗ trợ các câu hỏi liên quan đến "
        "sản phẩm, dịch vụ và chính sách của Rentzy thôi ạ. "
        "Nàng có cần tìm hiểu về thuê váy đi tiệc, gói membership hay chính sách cọc đồ không ạ?"
    )
    return {"reply_message": reply, "suggest_sales": False, "fallback_count": current_count, "suggested_options": None, "handled_by": "supervisor_guardrail"}


# ---------------------------------------------------------------------------
# Node 7: Temporary classifier/LLM unavailability
# ---------------------------------------------------------------------------
def system_busy_node(state: AgentState) -> Dict[str, Any]:
    """Return a deterministic retryable response without blaming the user intent."""
    session = session_service.get_session(state["session_id"])
    if state.get("collect_evidence"):
        return {"reply_message": "", "reply_evidence": {
            "kind": "service_status", "status": "temporarily_unavailable",
        }, "suggest_sales": False, "fallback_count": session.fallback_count,
            "suggested_options": None, "handled_by": "supervisor_system_busy"}
    logger.warning(
        "[Supervisor:SystemBusy] Session=%s Retryable=True Reason=%s",
        state["session_id"],
        state.get("classification_failure_reason"),
    )
    reply = (
        "Dạ hiện tại hệ thống Rentzy đang có lượng truy cập cao nên chưa thể xử lý "
        "chính xác yêu cầu của Nàng. Nàng vui lòng thử lại sau ít phút nhé ạ."
    )
    return {
        "reply_message": reply,
        "suggest_sales": False,
        "fallback_count": session.fallback_count,
        "suggested_options": None,
        "handled_by": "supervisor_system_busy",
    }


# ---------------------------------------------------------------------------
# Node 8: Upcoming Feature
# ---------------------------------------------------------------------------
def upcoming_feature_node(state: AgentState) -> Dict[str, Any]:
    """Xử lý các tính năng/intent đang trong kế hoạch phát triển (Upcoming)."""
    session_service.reset_fallback_count(state["session_id"])
    intent_info = INTENT_CATALOG.get(state["intent"], {})
    title = intent_info.get("title", state["intent"])
    if state.get("collect_evidence"):
        return {"reply_message": "", "reply_evidence": {
            "kind": "feature_status", "feature": title, "status": "not_available_in_chat",
        }, "sources": [], "fallback_count": 0, "suggest_sales": False,
            "suggested_options": None, "handled_by": "supervisor_upcoming"}
    logger.info("[Supervisor:Worker] Tính năng đang phát triển -> [UpcomingFeatureNode] ('%s')", title)

    suggested = ["Giới thiệu về Rentzy", "Xem các gói Membership", "Gặp chuyên viên tư vấn"]
    reply = (
        f"Dạ Nàng ơi! Tính năng **{title}** hiện đang được Rentzy hoàn thiện và sẽ sớm ra mắt (**Upcoming**) ạ.\n\n"
        "Trong thời gian này, Nàng có thể tham khảo thông tin giới thiệu dịch vụ, các gói hội viên Membership, hoặc liên hệ nhân viên hỗ trợ CSKH của Rentzy nhé!"
    )
    return {
        "reply_message": reply,
        "sources": [],
        "fallback_count": 0,
        "suggest_sales": False,
        "suggested_options": None,
        "handled_by": "supervisor_upcoming",
    }


# ---------------------------------------------------------------------------
# Router Logic Toàn Cục (4-Core Domain Architecture)
# ---------------------------------------------------------------------------
DOMAIN_AGENT_MAP: Dict[str, str] = {
    IntentEnum.OVERVIEW.value: "overview_agent",
    IntentEnum.PRODUCT.value: "product_agent",
    IntentEnum.BOOKING.value: "booking_agent",
    IntentEnum.SUPPORT.value: "support_agent",
}


def route_next_step(state: AgentState) -> str:
    if state.get("action_name"):
        target = "action_workflow"
    # Infrastructure failures are not user intent failures.
    elif state.get("classification_status") == "service_unavailable":
        target = "system_busy"
    # 1. Fallback & Guardrails
    elif state["intent"] == IntentEnum.FALLBACK.value:
        target = "out_of_scope"
    elif state.get("confidence", 0) < 0.70:
        target = "fallback"
    # CHỈ hỏi làm rõ khi câu hỏi THỰC SỰ mơ hồ VÀ KHÔNG PHẢI câu hỏi phức hợp
    elif state.get("need_clarification") and not state.get("is_compound", False):
        target = "clarification"
    # 2. Xử lý câu hỏi kép / phức hợp đa ý định (Compound Multi-Intent Routing)
    elif state.get("is_compound", False):
        all_intents = [state["intent"]] + (state.get("secondary_intents") or [])
        agents = {DOMAIN_AGENT_MAP.get(it) for it in all_intents if DOMAIN_AGENT_MAP.get(it)}
        if "product_agent" in agents:
            # Product facts must stay on the catalog/session path, including
            # multi-intent messages; the general knowledge node uses Qdrant.
            target = "product_agent"
            logger.info("[Supervisor:Router] Compound query with product -> [product_agent]")
        elif len(agents) == 1:
            target = list(agents)[0]
            logger.info("[Supervisor:Router] Compound Query (Cùng Domain Agent) -> [%s]", target)
        elif is_policy_question(state["message"], state.get("sub_intent")):
            logger.info("[Supervisor:Router] Compound Query (Đa Domain Agent: %s) -> [retrieve_knowledge]", agents)
            target = "retrieve_knowledge"
        else:
            target = DOMAIN_AGENT_MAP.get(state["intent"], "overview_agent")
    # 3. Điều hướng đơn lẻ thông thường theo Domain Map
    else:
        target = DOMAIN_AGENT_MAP.get(state["intent"], "overview_agent")

    logger.info("[Supervisor:Router] Điều hướng đến Target Node: [%s]", target)
    return target


def route_entry(state: AgentState) -> str:
    """
    Điều hướng ở cửa ngõ đầu vào:
    - Nếu là câu chào đơn giản (hello, xin chào, alo...) -> kích hoạt Fast Reply tức thì (< 5ms, Zero LLM).
    - Ngược lại -> chuyển sang Classifier và các Agent chuyên biệt.
    """
    if state.get("is_greeting"):
        return "fast_reply_greeting"
    return "classify"


# ---------------------------------------------------------------------------
# Build & Compile Main Dialogue Graph
# ---------------------------------------------------------------------------
def build_dialogue_graph():
    workflow = StateGraph(AgentState)

    # Inbound & Fast-Reply Nodes
    workflow.add_node("preprocess", preprocess_input_node)
    workflow.add_node("fast_reply_greeting", fast_reply_greeting_node)

    # Core Agent Nodes (4-Core Architecture)
    workflow.add_node("classify", classify_intent_node)
    workflow.add_node("action_workflow", action_workflow_node)
    workflow.add_node("overview_agent", overview_agent_node)
    workflow.add_node("product_agent", product_agent_node)
    workflow.add_node("booking_agent", booking_agent_node)
    workflow.add_node("support_agent", support_agent_node)
    workflow.add_node("retrieve_knowledge", retrieve_knowledge_node)
    workflow.add_node("clarification", ask_clarification_node)
    workflow.add_node("fallback", handle_fallback_node)
    workflow.add_node("contact_sales", contact_sales_node)
    workflow.add_node("out_of_scope", out_of_scope_node)
    workflow.add_node("system_busy", system_busy_node)
    workflow.add_node("upcoming_feature", upcoming_feature_node)

    # Entry point is preprocess
    workflow.set_entry_point("preprocess")

    # Conditional routing from preprocess
    workflow.add_conditional_edges(
        "preprocess",
        route_entry,
        {
            "fast_reply_greeting": "fast_reply_greeting",
            "classify": "classify",
        },
    )

    # Fast reply leads directly to END (No LLM called)
    workflow.add_edge("fast_reply_greeting", END)

    # Conditional routing from classify
    workflow.add_conditional_edges(
        "classify",
        route_next_step,
        {
            "overview_agent":    "overview_agent",
            "action_workflow":   "action_workflow",
            "product_agent":     "product_agent",
            "booking_agent":     "booking_agent",
            "support_agent":     "support_agent",
            "contact_sales":     "contact_sales",
            "out_of_scope":      "out_of_scope",
            "system_busy":       "system_busy",
            "clarification":     "clarification",
            "fallback":          "fallback",
            "upcoming_feature":  "upcoming_feature",
            "retrieve_knowledge": "retrieve_knowledge",
        },
    )

    # All terminal nodes → END
    workflow.add_edge("overview_agent", END)
    workflow.add_edge("action_workflow", END)
    workflow.add_edge("product_agent", END)
    workflow.add_edge("booking_agent", END)
    workflow.add_edge("support_agent", END)
    workflow.add_edge("retrieve_knowledge", END)
    workflow.add_edge("clarification", END)
    workflow.add_edge("fallback", END)
    workflow.add_edge("contact_sales", END)
    workflow.add_edge("out_of_scope", END)
    workflow.add_edge("system_busy", END)
    workflow.add_edge("upcoming_feature", END)

    return workflow.compile()


dialogue_graph = build_dialogue_graph()
