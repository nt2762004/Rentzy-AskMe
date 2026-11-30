"""
State schema for Product Agent (Multi-Agent Architecture).
"""

from typing import Any, Dict, List, Optional
from typing_extensions import TypedDict


class ProductAgentState(TypedDict):
    session_id: str
    message: str
    chat_history: List[Dict[str, str]]
    sub_intent: str
    classification_status: Optional[str]
    retrieved_chunks: List[str]
    sources: List[Dict[str, Any]]
    products: Optional[List[Dict[str, Any]]]
    reply_message: str
    suggest_sales: bool
    suggested_options: Optional[List[str]]
    need_clarification: bool
    handled_by: Optional[str]
    image_bytes: Optional[bytes]
    image_mime_type: Optional[str]
    is_first_turn: Optional[bool]
    intent_detail: Optional[str]
    referenced_products: List[Dict[str, Any]]
    ambiguous_products: List[Dict[str, Any]]
    actions: List[Dict[str, str]]
    visual_result_type: Optional[str]
    visual_search_issue: Optional[str]
    recommendation_products: List[Dict[str, Any]]
    product_contexts: List[Dict[str, Any]]
    reference_reason: Optional[str]
    collect_evidence: Optional[bool]
    reply_evidence: Optional[Dict[str, Any]]
    reply_evidence_items: Optional[List[Dict[str, Any]]]
    operation_type: Optional[str]
    tool_call: Optional[Dict[str, Any]]
    tool_result: Optional[Dict[str, Any]]
    tool_evidence: Optional[Dict[str, Any]]
