"""
Execution nodes for Booking Agent sub-graph.
"""

import logging
from typing import Any, Dict

from app.agents.booking.state import BookingAgentState
from app.agents.booking.prompts import (
    BOOKING_RENTAL_REPLY,
    MEMBERSHIP_ENROLL_REPLY,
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
    """
    Phản hồi thông tin tính năng Booking / Enroll (Upcoming) kèm hướng dẫn hotline/showroom.
    """
    booking_type = state.get("booking_type", "rental_booking")
    if state.get("collect_evidence"):
        return {
            "reply_message": "",
            "reply_evidence": {
                "kind": "booking", "booking_type": booking_type,
                "chat_feature_status": "not_available",
                "hotline": "0798969040",
                "showroom": "51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh",
            },
            "suggest_sales": False, "suggested_options": None,
            "handled_by": "booking_agent",
        }
    if booking_type == "membership_enrollment":
        reply = MEMBERSHIP_ENROLL_REPLY
        suggested = ["Xem quyền lợi gói Membership", "Tìm hiểu chính sách thuê", "Gặp chuyên viên tư vấn"]
    else:
        reply = BOOKING_RENTAL_REPLY
        suggested = ["Tìm mẫu váy khác", "Xem bảng giá thuê", "Chính sách đặt cọc"]

    return {
        "reply_message": reply,
        "suggest_sales": True,
        "suggested_options": None,
        "handled_by": "booking_agent",
    }
