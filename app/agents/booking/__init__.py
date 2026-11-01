"""
Booking Agent Package
=====================
Chịu trách nhiệm tiếp nhận và xử lý các yêu cầu Đặt lịch thuê đồ & Đăng ký gói Membership:
  - rental_booking: Đặt lịch thuê mẫu trang phục cụ thể
  - membership_enrollment: Đăng ký / kích hoạt gói hội viên
"""

from app.agents.booking.state import BookingAgentState
from app.agents.booking.prompts import (
    HOTLINE_NUMBER,
    SHOWROOM_ADDRESS,
    BOOKING_RENTAL_REPLY,
    MEMBERSHIP_ENROLL_REPLY,
)
from app.agents.booking.graph import booking_graph, run

__all__ = [
    "BookingAgentState",
    "HOTLINE_NUMBER",
    "SHOWROOM_ADDRESS",
    "BOOKING_RENTAL_REPLY",
    "MEMBERSHIP_ENROLL_REPLY",
    "booking_graph",
    "run",
]
