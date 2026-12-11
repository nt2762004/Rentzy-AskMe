import logging
import re
import warnings
warnings.filterwarnings("ignore")

from typing import Dict, Any, List, Optional, TypedDict
from langgraph.graph import StateGraph, END

from app.core.intents import INTENT_CATALOG, IntentEnum, INTENT_TO_TOPIC_MAP, is_policy_question
from app.core.contact_policy import is_direct_support_request
from app.core.greetings import (
    is_simple_greeting,
)
from app.services.classifier import IntentClassificationResult, intent_classifier
from app.services.session import session_service
from app.core.pii import sanitize_chat_history_for_llm
from app.services.search import search_service
from app.services.reply_evidence import action_result_evidence
from app.services.llm_prompt import prepare_history, redact_profile_values
from app.core.actions import ActionRequest
from app.core.observability import log_agent_event
from app.services.action_workflow import action_workflow_service
from app.tools.registry import TOOL_REGISTRY
from app.schemas.knowledge import SearchRequest, SearchFilter

# Sub-agents (4-Core Architecture)
from app.agents import overview, product, booking, support
from app.services.product_context import (
    _all_products,
    catalog_overview_sub_intent,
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
    reply_error: Optional[str]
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
    tool_calls: Optional[List[Dict[str, Any]]]
    tool_source: Optional[str]
    tool_user_confirmed: Optional[bool]
    require_contact_info: Optional[bool]
    offer_contact: Optional[bool]
    clarification_prompt: Optional[str]
    visual_result_type: Optional[str]
    recommendation_products: Optional[List[Dict[str, Any]]]
    reference_reason: Optional[str]
    fact_followup_sub_intent: Optional[str]
    product_history_request: Optional[bool]
    has_pending_consultation_offer: Optional[bool]
    contact_verified: Optional[bool]
    collect_evidence: Optional[bool]
    reply_evidence: Optional[Dict[str, Any]]
    reply_evidence_items: Optional[List[Dict[str, Any]]]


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
        log_agent_event(
            logger, "context", "product_references_resolved",
            references=len(referenced_products), reason=resolution_reason,
        )
    elif ambiguous_products:
        log_agent_event(
            logger, "context", "product_references_ambiguous",
            references=len(ambiguous_products), reason="multiple_candidates",
        )
    log_agent_event(
        logger, "preprocess", "input_prepared",
        message_chars=len(state["message"]), greeting=is_greeting,
        references=len(referenced_products),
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
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = fast_reply_greeting_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="overview")
    session_service.reset_fallback_count(state["session_id"])
    return {
        "intent": IntentEnum.RENTZY_OVERVIEW.value,
        "reply_message": "",
        "reply_evidence": {"kind": "greeting", "first_turn": bool(state.get("is_first_turn"))},
        "handled_by": "fast_reply_greeting",
    }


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
        "has_pending_consultation_offer": bool(
            state.get("has_pending_consultation_offer") or session.pending_consultation_offer
        ),
    }
    classifier_history = chat_history_dicts + [{
        "role": "backend_context",
        "content": str(classifier_context),
        "context": classifier_context,
    }]
    guarded_duration_intent = catalog_rental_duration_sub_intent(state["message"]) if session.product_contexts else None
    guarded_size_intent = catalog_size_sub_intent(state["message"]) if not guarded_duration_intent else None
    guarded_price_intent = catalog_price_sub_intent(state["message"]) if session.product_contexts else None
    guarded_overview_intent = (
        catalog_overview_sub_intent(state["message"])
        if session.product_contexts and not (guarded_duration_intent or guarded_size_intent or guarded_price_intent)
        else None
    )
    from app.services.knowledge_media_policy import is_knowledge_image_request

    image_request = (
        is_product_image_request(state["message"])
        and bool(session.product_contexts)
        and not is_knowledge_image_request(state["message"])
    )
    inherited_fact_intent = state.get("fact_followup_sub_intent")
    if image_request or guarded_duration_intent or guarded_size_intent or guarded_price_intent or guarded_overview_intent or inherited_fact_intent or state.get("product_history_request"):
        selected_sub_intent = (
            "product_image" if image_request else
            "product_history" if state.get("product_history_request") else
            guarded_duration_intent or guarded_size_intent or guarded_price_intent or guarded_overview_intent or inherited_fact_intent
        )
        result = IntentClassificationResult(
            intent="product",
            sub_intent=selected_sub_intent,
            confidence=1.0,
            need_clarification=False,
            classification_status="heuristic",
            reasoning="Backend recognized a question about displayed products",
        )
        log_agent_event(
            logger, "classify", "backend_fact_guard",
            intent=result.intent, sub_intent=result.sub_intent,
            confidence=result.confidence, reason="displayed_product_context",
        )
    else:
        result = intent_classifier.classify(
            state["message"], chat_history=classifier_history,
        )

    # A classifier outage must not discard a product reference that the
    # backend already resolved from cards displayed in this session. The
    # product agent can safely acknowledge that identity without guessing a
    # business action or any missing product fact.
    if result.classification_status == "service_unavailable" and (
        state.get("referenced_products") or state.get("ambiguous_products")
    ):
        result.intent = IntentEnum.PRODUCT.value
        result.sub_intent = "product_reference"
        result.confidence = 1.0
        result.need_clarification = False
        result.reasoning = "Backend resolved displayed product context while classifier was unavailable"
    intent_info = INTENT_CATALOG.get(result.intent, {})
    intent_title = intent_info.get("title", "Không xác định")

    log_agent_event(
        logger, "classify", "intent_classified",
        intent=result.intent, sub_intent=result.sub_intent,
        confidence=round(result.confidence, 2),
        classification_status=result.classification_status,
        compound=result.is_compound,
    )

    if result.classification_status != "service_unavailable":
        session.current_intent = result.intent
        session_service.save_session(session)
        if result.classification_status == "heuristic" and result.failure_reason:
            log_agent_event(
                logger, "classify", "classifier_degraded",
                level=logging.WARNING, source="heuristic",
                reason=result.failure_reason or "unknown",
            )
    else:
        log_agent_event(
            logger, "classify", "classifier_unavailable",
            level=logging.WARNING, reason=result.failure_reason or "unknown",
        )

    from app.services.visual_contact_interest import is_product_detail_request, is_standalone_interest, visual_interest_product
    from app.services.consultation_flow import consultation_decision

    proposed_tools = list(result.tool_calls or [])
    if len(proposed_tools) > 1:
        log_agent_event(
            logger, "guard", "extra_tool_proposals_ignored",
            level=logging.WARNING, reason="one_tool_per_turn_task",
            products=len(proposed_tools) - 1,
        )
    first_proposal = proposed_tools[0] if proposed_tools else None
    action_name = first_proposal.name if first_proposal else result.action_name
    action_arguments = (
        dict(first_proposal.arguments)
        if first_proposal else dict(result.action_arguments or {})
    )
    normalized_consultation = normalize_text(state["message"])
    asks_for_consultation = any(
        token in normalized_consultation
        for token in ("tu van", "lien he", "bieu mau", "form")
    )
    has_product_detail_overlap = is_product_detail_request(state["message"]) and bool(
        state.get("referenced_products") or state.get("ambiguous_products")
    )
    llm_support_consultation = (
        result.classification_status == "success"
        and not result.is_compound
        and result.intent == IntentEnum.SUPPORT.value
        and action_name == "request_consultation"
        and not has_product_detail_overlap
    )
    consultation_request = (
        is_direct_support_request(state["message"])
        or (consultation_decision(state["message"]) == "accepted"
            and is_standalone_interest(state["message"]))
        or llm_support_consultation
        or (action_name in {"offer_visual_contact", "request_consultation"}
            and asks_for_consultation and is_standalone_interest(state["message"]))
    )
    if consultation_request:
        action_name = "request_consultation"
    catalog_fact_intent = not consultation_request and result.intent == "product" and result.sub_intent in {
        "product_overview", "product_size", "product_price_size", "product_price", "product_rental_duration",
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
            log_agent_event(
                logger, "guard", "visual_selection_required",
                products=len(candidate_ids), reason="multiple_visual_products",
            )
        if not is_product_detail_request(state["message"]):
            result.need_clarification = True
            result.suggested_options = None
            clarification_prompt = "product_selection_required"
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
        result.need_clarification = False
        result.suggested_options = None
        clarification_prompt = None
    else:
        if pending_ids and result.intent != "product":
            session_service.set_pending_visual_selection(state["session_id"], [])
        if result.classification_status == "service_unavailable":
            result.need_clarification = True
            clarification_prompt = "classifier_unavailable"
        else:
            clarification_prompt = None

    tool_source = (
        "internal" if action_name == "offer_visual_contact" else
        "heuristic" if result.classification_status == "heuristic" else
        "llm"
    )
    tool_user_confirmed = bool(
        action_name == "request_consultation" and consultation_request
    )
    planned_tool = (
        ActionRequest(
            name=action_name,
            arguments=action_arguments or {},
            source=tool_source,
            confidence=result.confidence,
        )
        if action_name else None
    )
    log_agent_event(
        logger, "decision", "backend_policy_applied",
        intent=result.intent, sub_intent=result.sub_intent,
        tool=action_name, classification_status=result.classification_status,
        reason=clarification_prompt or "policy_passed",
    )
    if action_name:
        log_agent_event(
            logger, "tool", "tool_planned",
            tool=action_name, source=tool_source,
            result_status="planned", call_id=planned_tool.call_id,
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
        "tool_calls": (
            [planned_tool.model_dump(mode="python")]
            if planned_tool else []
        ),
        "tool_source": tool_source if action_name else None,
        "tool_user_confirmed": tool_user_confirmed,
        "clarification_prompt": clarification_prompt,
        "referenced_products": fact_references if catalog_fact_intent else image_references,
        "ambiguous_products": fact_ambiguous if catalog_fact_intent else image_ambiguous,
        "reference_reason": state.get("reference_reason"),
    }


# ---------------------------------------------------------------------------
# Node 1b: Execute a structured backend action selected by LLM/fallback
# ---------------------------------------------------------------------------
def tool_execution_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        return render_node_evidence(
            state,
            tool_execution_node({**state, "collect_evidence": True}),
            agent="general",
        )
    selected = (state.get("tool_calls") or [{}])[0]
    action_name = str(selected.get("name") or state.get("action_name") or "")
    source = str(selected.get("source") or state.get("tool_source") or "llm")
    request_data = {
        "name": action_name,
        "arguments": selected.get("arguments") or state.get("action_arguments") or {},
        "source": source,
        "confidence": selected.get("confidence", state.get("confidence")),
    }
    if selected.get("call_id"):
        request_data["call_id"] = selected["call_id"]
    result = action_workflow_service.execute(
        state["session_id"],
        ActionRequest(**request_data),
        user_confirmed=bool(state.get("tool_user_confirmed")),
    )
    products = result.data.get("products") or []
    if products:
        session_service.add_product_context(
            state["session_id"],
            [{**item, "display_kind": "matched"} for item in products],
            source="text_product_search",
        )
    return {
        "intent": action_workflow_service.intent_for(action_name),
        "confidence": state.get("confidence", 1.0),
        "reply_message": "",
        "reply_evidence": action_result_evidence(action_name, result),
        "reply_evidence_items": [action_result_evidence(action_name, result)],
        "actions": result.actions,
        "need_clarification": False,
        "require_contact_info": result.status == "requires_information",
        # Contact-channel controls are explicit structured actions. Never infer
        # a Zalo button from a consultation or hotline request.
        "suggest_sales": False,
        "suggested_options": None,
        # Preserve the public response contract while the implementation is now
        # backed by ToolExecutor.
        "handled_by": "action_workflow",
        "offer_contact": result.data.get("offer_contact") is True,
        "referenced_products": [result.data["product"]] if result.data.get("product") else state.get("referenced_products"),
        "products": products or None,
    }


# One-release compatibility alias for tests and persisted imports.
action_workflow_node = tool_execution_node


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Node 2a: Overview Agent Node (Universal Knowledge Agent — Qdrant)
# ---------------------------------------------------------------------------
def overview_agent_node(state: AgentState) -> Dict[str, Any]:
    """
    Uỷ quyền cho Overview Agent (Universal Knowledge: Thương hiệu, Showroom, Chính sách cọc/thuê/đổi trả/hàng nhập mới, Membership).
    """
    session_service.reset_fallback_count(state["session_id"])
    log_agent_event(logger, "agent", "agent_started", agent="overview_agent")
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
    log_agent_event(logger, "agent", "agent_started", agent="product_agent")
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
    log_agent_event(logger, "agent", "agent_started", agent="booking_agent")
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
    log_agent_event(logger, "agent", "agent_started", agent="support_agent")
    output = support.run(state)
    output["handled_by"] = "support_agent"
    return output






# ---------------------------------------------------------------------------
# Node 2b: Retrieve Knowledge (generic — cho các intent active khác)
# ---------------------------------------------------------------------------
def retrieve_knowledge_node(state: AgentState) -> Dict[str, Any]:
    """Retrieve policy evidence without writing or changing the answer."""
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = retrieve_knowledge_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="general")
    session_service.reset_fallback_count(state["session_id"])
    all_intents = [state["intent"]] + (state.get("secondary_intents") or [])
    if IntentEnum.PRODUCT.value in all_intents or not is_policy_question(state["message"], state.get("sub_intent")):
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "knowledge", "status": "not_applicable", "facts": []},
            "sources": [], "fallback_count": 0, "suggest_sales": False,
            "suggested_options": None, "handled_by": "supervisor_no_data",
        }
    is_compound = state.get("is_compound", False)
    topic_filter = None if is_compound else INTENT_TO_TOPIC_MAP.get(state["intent"], state["intent"])
    if topic_filter == "fallback":
        topic_filter = None
    request = SearchRequest(
        query=state["message"], top_k=4 if is_compound else 3,
        filter=SearchFilter(status="active", topic=topic_filter),
    )
    result = search_service.search_knowledge(request)
    if result.total_results == 0 and topic_filter:
        request.filter.topic = None
        result = search_service.search_knowledge(request)
    if result.total_results == 0:
        return {
            "reply_message": "",
            "reply_evidence": {"kind": "knowledge", "status": "no_evidence", "facts": []},
            "sources": [], "fallback_count": 0, "suggest_sales": True,
            "suggested_options": None, "handled_by": "supervisor_no_data",
        }
    from app.services.ingestion import build_rag_facts_and_sources

    facts, sources = build_rag_facts_and_sources(result.results, include_doc_prefix=False)
    return {
        "reply_message": "",
        "reply_evidence": {"kind": "knowledge", "status": "found", "facts": facts, "sources": sources},
        "sources": sources, "fallback_count": 0, "suggest_sales": False,
        "suggested_options": None, "handled_by": "general_knowledge_agent",
    }


# ---------------------------------------------------------------------------
def ask_clarification_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = ask_clarification_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="general")
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "clarification", "reason": state.get("clarification_prompt") or "ambiguous_request",
            "options": state.get("suggested_options") or [],
        },
        "need_clarification": True, "suggest_sales": False,
        "suggested_options": state.get("suggested_options"),
        "handled_by": "supervisor_clarification",
    }


# ---------------------------------------------------------------------------
def handle_fallback_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = handle_fallback_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="general")
    count = session_service.increment_fallback_count(state["session_id"])
    return {
        "reply_message": "",
        "reply_evidence": {"kind": "clarification", "reason": "low_confidence", "attempts": count},
        "suggest_sales": count >= 2, "fallback_count": count,
        "suggested_options": None, "handled_by": "supervisor_fallback",
    }


# ---------------------------------------------------------------------------
def contact_sales_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = contact_sales_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="support")
    from app.agents.support.contact import SUPPORT_PHONE
    from app.agents.overview.prompts import SHOWROOM_ADDRESS
    session_service.reset_fallback_count(state["session_id"])
    return {
        "reply_message": "",
        "reply_evidence": {"kind": "support_channels", "hotline": SUPPORT_PHONE, "showroom": SHOWROOM_ADDRESS},
        "suggest_sales": True, "fallback_count": 0,
        "suggested_options": None, "handled_by": "support_sales_agent",
    }


# ---------------------------------------------------------------------------
def out_of_scope_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = out_of_scope_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="general")
    count = session_service.increment_fallback_count(state["session_id"])
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "out_of_scope",
            "supported_topics": ["s?n ph?m", "d?ch v? thu?", "ch?nh s?ch Rentzy"],
        },
        "suggest_sales": count >= 2, "fallback_count": count,
        "suggested_options": None, "handled_by": "supervisor_guardrail",
    }


# ---------------------------------------------------------------------------
def system_busy_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = system_busy_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="general")
    session = session_service.get_session(state["session_id"])
    return {
        "reply_message": "",
        "reply_evidence": {"kind": "service_status", "status": "temporarily_unavailable"},
        "suggest_sales": False, "fallback_count": session.fallback_count,
        "suggested_options": None, "handled_by": "supervisor_system_busy",
    }


# ---------------------------------------------------------------------------
def upcoming_feature_node(state: AgentState) -> Dict[str, Any]:
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = upcoming_feature_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="general")
    session_service.reset_fallback_count(state["session_id"])
    title = INTENT_CATALOG.get(state["intent"], {}).get("title", state["intent"])
    return {
        "reply_message": "",
        "reply_evidence": {"kind": "feature_status", "feature": title, "status": "not_available_in_chat"},
        "sources": [], "fallback_count": 0, "suggest_sales": False,
        "suggested_options": None, "handled_by": "supervisor_upcoming",
    }


# ---------------------------------------------------------------------------
DOMAIN_AGENT_MAP: Dict[str, str] = {
    IntentEnum.OVERVIEW.value: "overview_agent",
    IntentEnum.PRODUCT.value: "product_agent",
    IntentEnum.BOOKING.value: "booking_agent",
    IntentEnum.SUPPORT.value: "support_agent",
}


def route_next_step(state: AgentState) -> str:
    reason = "intent_domain_map"
    if state.get("action_name"):
        definition = TOOL_REGISTRY.get(str(state.get("action_name")))
        if definition and definition.category == "catalog":
            target = "product_agent"
            reason = "catalog_tool_selected"
        else:
            target = "action_workflow"
            reason = "tool_selected"
    # A classifier provider outage is not a full service outage. Preserve a
    # backend-resolved product reference; otherwise ask the customer to
    # restate the request instead of claiming the whole service is down.
    elif state.get("classification_status") == "service_unavailable":
        if state.get("intent") == IntentEnum.PRODUCT.value and (
            state.get("referenced_products") or state.get("ambiguous_products")
        ):
            target = "product_agent"
            reason = "grounded_product_during_classifier_outage"
        else:
            target = "clarification"
            reason = "classifier_unavailable"
    # 1. Fallback & Guardrails
    elif state["intent"] == IntentEnum.FALLBACK.value:
        target = "out_of_scope"
        reason = "out_of_scope_intent"
    elif state.get("confidence", 0) < 0.70:
        target = "fallback"
        reason = "low_confidence"
    # CHỈ hỏi làm rõ khi câu hỏi THỰC SỰ mơ hồ VÀ KHÔNG PHẢI câu hỏi phức hợp
    elif state.get("need_clarification") and not state.get("is_compound", False):
        target = "clarification"
        reason = "clarification_required"
    # 2. Xử lý câu hỏi kép / phức hợp đa ý định (Compound Multi-Intent Routing)
    elif state.get("is_compound", False):
        all_intents = [state["intent"]] + (state.get("secondary_intents") or [])
        agents = {DOMAIN_AGENT_MAP.get(it) for it in all_intents if DOMAIN_AGENT_MAP.get(it)}
        if "product_agent" in agents:
            # Product facts must stay on the catalog/session path, including
            # multi-intent messages; the general knowledge node uses Qdrant.
            target = "product_agent"
            reason = "compound_contains_product"
        elif len(agents) == 1:
            target = list(agents)[0]
            reason = "compound_single_domain"
        elif is_policy_question(state["message"], state.get("sub_intent")):
            target = "retrieve_knowledge"
            reason = "compound_policy_question"
        else:
            target = DOMAIN_AGENT_MAP.get(state["intent"], "overview_agent")
            reason = "compound_primary_intent"
    # 3. Điều hướng đơn lẻ thông thường theo Domain Map
    else:
        target = DOMAIN_AGENT_MAP.get(state["intent"], "overview_agent")

    log_agent_event(
        logger, "route", "agent_selected",
        from_agent="supervisor", to_agent=target,
        intent=state.get("intent"), sub_intent=state.get("sub_intent"),
        reason=reason,
    )
    return target


def route_entry(state: AgentState) -> str:
    """
    Điều hướng ở cửa ngõ đầu vào:
    - Nếu là câu chào đơn giản (hello, xin chào, alo...) -> kích hoạt Fast Reply tức thì (< 5ms, Zero LLM).
    - Ngược lại -> chuyển sang Classifier và các Agent chuyên biệt.
    """
    target = "fast_reply_greeting" if state.get("is_greeting") else "classify"
    log_agent_event(
        logger, "route", "entry_selected",
        from_agent="supervisor", to_agent=target,
        reason="fast_greeting" if state.get("is_greeting") else "classification_required",
    )
    return target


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
    workflow.add_node("action_workflow", tool_execution_node)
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
