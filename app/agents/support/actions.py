"""Structured backend action handlers owned by the Support Agent."""

from __future__ import annotations

from typing import Any, Dict

from app.agents.support.contact import (
    SUPPORT_PHONE_DISPLAY,
    build_call_support_action,
    build_open_zalo_action,
)
from app.core.actions import ActionResult


def handle_get_support_hotline(
    session_id: str,
    arguments: Dict[str, Any],
) -> ActionResult:
    del session_id, arguments
    return ActionResult(
        status="success",
        response_code="SUPPORT_HOTLINE_READY",
        reply_message=(
            f"Nàng có thể liên hệ Hotline Rentzy **{SUPPORT_PHONE_DISPLAY}** "
            "hoặc nhấn nút bên dưới để gọi trực tiếp nhé ạ."
        ),
        actions=[build_call_support_action()],
        action_name="get_support_hotline",
    )


def handle_get_zalo_support(
    session_id: str,
    arguments: Dict[str, Any],
) -> ActionResult:
    del session_id, arguments
    return ActionResult(
        status="success",
        response_code="SUPPORT_ZALO_READY",
        reply_message="Nàng có thể nhấn nút bên dưới để nhắn trực tiếp với Rentzy qua Zalo nhé ạ.",
        actions=[build_open_zalo_action()],
        action_name="get_zalo_support",
    )


def handle_request_consultation(
    session_id: str,
    arguments: Dict[str, Any],
) -> ActionResult:
    del session_id
    customer_name = str(arguments.get("full_name") or "Nàng").strip()
    return ActionResult(
        status="success",
        response_code="CONSULTATION_RECORDED_IN_SESSION",
        data={"recorded_in_session": True},
        reply_message=(
            f"Rentzy đã ghi nhận thông tin của Nàng **{customer_name}** để tiếp tục hỗ trợ tư vấn. "
            f"Nàng cũng có thể liên hệ Hotline **{SUPPORT_PHONE_DISPLAY}** qua nút bên dưới nhé ạ."
        ),
        actions=[build_call_support_action()],
        action_name="request_consultation",
    )
