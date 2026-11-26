"""
State schema for Booking Agent (Multi-Agent Architecture).
"""

from typing import Any, Dict, List, Optional
from typing_extensions import TypedDict


class BookingAgentState(TypedDict):
    session_id: str
    message: str
    chat_history: List[Dict[str, str]]
    booking_type: str  # "rental_booking" hoặc "membership_enrollment"
    sub_intent: str
    classification_status: str
    reply_message: str
    suggest_sales: bool
    suggested_options: Optional[List[str]]
    handled_by: Optional[str]
    collect_evidence: Optional[bool]
    reply_evidence: Optional[Dict[str, Any]]
