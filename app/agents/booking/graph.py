"""
StateGraph definition and execution entry point for Booking Agent.
"""

import logging
from typing import Any, Dict
from langgraph.graph import StateGraph, END

from app.agents.booking.state import BookingAgentState
from app.agents.booking.nodes import (
    analyze_booking_query_node,
    generate_booking_response_node,
)

logger = logging.getLogger(__name__)


def build_booking_graph():
    workflow = StateGraph(BookingAgentState)
    workflow.add_node("analyze_query", analyze_booking_query_node)
    workflow.add_node("generate_response", generate_booking_response_node)

    workflow.set_entry_point("analyze_query")
    workflow.add_edge("analyze_query", "generate_response")
    workflow.add_edge("generate_response", END)

    return workflow.compile()


booking_graph = build_booking_graph()


def run(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Entry point thực thi Booking Agent từ Main Dialogue Graph (Supervisor).
    """
    logger.info("[BookingAgent:Start] message_length=%d", len(state.get("message") or ""))

    sub_state: BookingAgentState = {
        "session_id": state["session_id"],
        "message": state["message"],
        "chat_history": state.get("chat_history", []),
        "booking_type": "",
        "sub_intent": state.get("sub_intent") or "",
        "classification_status": state.get("classification_status") or "",
        "reply_message": "",
        "suggest_sales": False,
        "suggested_options": None,
        "handled_by": "booking_agent",
        "collect_evidence": state.get("collect_evidence", False),
    }

    result = booking_graph.invoke(sub_state)

    logger.info("  └── [BookingAgent:Exit] Hoàn tất -> Trả kết quả về Supervisor")

    return {
        "reply_message": result.get("reply_message", ""),
        "reply_evidence": result.get("reply_evidence"),
        "sources": [],
        "products": None,
        "fallback_count": 0,
        "suggest_sales": False,
        "suggested_options": result.get("suggested_options"),
        "need_clarification": False,
        "handled_by": "booking_agent",
    }
