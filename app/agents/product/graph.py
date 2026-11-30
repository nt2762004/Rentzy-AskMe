"""
StateGraph definition and execution entry point for Product Agent.
"""

import logging
import time
from typing import Any, Dict
from langgraph.graph import StateGraph, END

from app.agents.product.state import ProductAgentState
from app.agents.product.nodes import (
    analyze_product_query_node,
    build_no_tool_evidence_node,
    build_product_clarification_node,
    execute_product_tool_node,
    generate_product_response_node,
    prepare_product_operation_node,
    retrieve_product_knowledge_node,
    route_product_operation,
)
from app.core.config import settings
from app.core.observability import log_agent_event

logger = logging.getLogger(__name__)


def build_product_graph():
    """
    Xây dựng Sub-Graph cho Product Agent:
    analyze_query -> prepare_operation -> route -> execute/no-tool -> evidence -> END
    """
    workflow = StateGraph(ProductAgentState)

    workflow.add_node("analyze_query", analyze_product_query_node)
    if not settings.ENABLE_UNIFIED_PRODUCT_TOOL_GRAPH:
        workflow.add_node("retrieve_knowledge", retrieve_product_knowledge_node)
        workflow.add_node("generate_response", generate_product_response_node)
        workflow.set_entry_point("analyze_query")
        workflow.add_edge("analyze_query", "retrieve_knowledge")
        workflow.add_edge("retrieve_knowledge", "generate_response")
        workflow.add_edge("generate_response", END)
        return workflow.compile()
    workflow.add_node("prepare_operation", prepare_product_operation_node)
    workflow.add_node("execute_catalog_tool", execute_product_tool_node)
    workflow.add_node("execute_visual_tool", execute_product_tool_node)
    workflow.add_node("build_no_tool_evidence", build_no_tool_evidence_node)
    workflow.add_node("clarification", build_product_clarification_node)
    workflow.add_node("build_product_evidence", generate_product_response_node)

    workflow.set_entry_point("analyze_query")
    workflow.add_edge("analyze_query", "prepare_operation")
    workflow.add_conditional_edges(
        "prepare_operation",
        route_product_operation,
        {
            "catalog_tool": "execute_catalog_tool",
            "visual_tool": "execute_visual_tool",
            "no_tool": "build_no_tool_evidence",
            "clarification": "clarification",
        },
    )
    workflow.add_edge("execute_catalog_tool", "build_product_evidence")
    workflow.add_edge("execute_visual_tool", "build_product_evidence")
    workflow.add_edge("build_no_tool_evidence", "build_product_evidence")
    workflow.add_edge("clarification", "build_product_evidence")
    workflow.add_edge("build_product_evidence", END)

    return workflow.compile()


product_graph = build_product_graph()


def run(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Entry point thực thi Product Agent từ Main Dialogue Graph (Supervisor).
    """
    started = time.perf_counter()
    log_agent_event(
        logger, "agent", "product_agent_started",
        agent="product_agent",
        message_chars=len(state.get("message") or ""),
    )

    sub_state: ProductAgentState = {
        "session_id": state["session_id"],
        "message": state["message"],
        "chat_history": state.get("chat_history", []),
        "sub_intent": state.get("sub_intent") or "",
        "classification_status": state.get("classification_status"),
        "retrieved_chunks": [],
        "sources": [],
        "products": state.get("products"),
        "reply_message": "",
        "suggest_sales": False,
        "suggested_options": state.get("suggested_options"),
        "need_clarification": state.get("need_clarification", False),
        "handled_by": "product_agent",
        "image_bytes": state.get("image_bytes"),
        "image_mime_type": state.get("image_mime_type"),
        "is_first_turn": state.get("is_first_turn", False),
        "intent_detail": state.get("intent_detail"),
        "referenced_products": state.get("referenced_products") or [],
        "ambiguous_products": state.get("ambiguous_products") or [],
        "actions": [],
        "visual_result_type": state.get("visual_result_type"),
        "visual_search_issue": state.get("visual_search_issue"),
        "recommendation_products": state.get("recommendation_products") or [],
        "product_contexts": state.get("product_contexts") or [],
        "reference_reason": state.get("reference_reason"),
        "collect_evidence": state.get("collect_evidence", False),
        "operation_type": None,
        "tool_call": (state.get("tool_calls") or [None])[0],
        "tool_result": None,
        "tool_evidence": None,
    }

    result = product_graph.invoke(sub_state)

    log_agent_event(
        logger, "agent", "product_agent_completed",
        agent="product_agent",
        result_status=result.get("visual_result_type") or "success",
        products=len(result.get("products") or []),
        recommendations=len(result.get("recommendation_products") or []),
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )

    return {
        "reply_message": result.get("reply_message", ""),
        "reply_evidence": result.get("reply_evidence"),
        "reply_evidence_items": result.get("reply_evidence_items") or (
            [result["reply_evidence"]] if isinstance(result.get("reply_evidence"), dict) else []
        ),
        "sources": result.get("sources", []),
        "products": result.get("products"),
        "fallback_count": 0,
        "suggest_sales": False,
        "suggested_options": result.get("suggested_options"),
        "need_clarification": result.get("need_clarification", False),
        "handled_by": "product_agent",
        "actions": result.get("actions") or [],
        "visual_result_type": result.get("visual_result_type"),
        "visual_search_issue": result.get("visual_search_issue"),
        "recommendation_products": result.get("recommendation_products") or [],
    }
