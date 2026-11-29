"""
Execution nodes for Booking Agent sub-graph.
"""

import logging
from typing import Any, Dict

from app.agents.booking.state import BookingAgentState
from app.agents.booking.prompts import (
    HOTLINE_NUMBER,
)

logger = logging.getLogger(__name__)


def analyze_booking_query_node(state: BookingAgentState) -> Dict[str, Any]:
    """
    Phân loại nhu cầu đặt đồ hay đăng ký gói membership.
    """
    if state.get("classification_status") == "success":
        return {"booking_type": state.get("sub_intent") or "rental_booking"}

    # Degraded fallback only: the normal path consumes Supervisor's decision.
    msg = state["message"].lower()
    if any(kw in msg for kw in ["đăng ký gói", "mua gói", "kích hoạt gói", "đăng ký membership", "tham gia membership", "mua membership"]):
        booking_type = "membership_enrollment"
    else:
        booking_type = "rental_booking"

    logger.info("  └── [BookingAgent:Type] Booking Type: '%s'", booking_type)
    return {"booking_type": booking_type}


def generate_booking_response_node(state: BookingAgentState) -> Dict[str, Any]:
    """Provide booking status to the shared reply writer."""
    if not state.get("collect_evidence"):
        from app.services.reply_writer import render_node_evidence
        result = generate_booking_response_node({**state, "collect_evidence": True})
        return render_node_evidence(state, result, agent="booking")
    booking_type = state.get("booking_type", "rental_booking")
    return {
        "reply_message": "",
        "reply_evidence": {
            "kind": "booking", "booking_type": booking_type,
            "chat_feature_status": "not_available",
            "consultation_available": True,
            "consultation_purpose": (
                "Hỗ trợ đặt thuê với nhân viên Rentzy"
                if booking_type == "rental_booking"
                else "Hỗ trợ đăng ký gói với nhân viên Rentzy"
            ),
            "hotline": HOTLINE_NUMBER,
        },
        "suggest_sales": False, "suggested_options": None,
        "handled_by": "booking_agent",
    }
