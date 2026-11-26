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
    from app.services.consultation_export import enqueue_contact
    from app.services.session import session_service

    # The action workflow has already verified the session identity. Persist
    # the handoff before returning a success result to the customer.
    session = session_service.get_session(session_id)
    profile = session.user_profile or {}
    already_queued_on_resume = bool(
        session.consultation_requested and session.pending_action
        and session.pending_action.name == "request_consultation"
        and session.pending_action.status == "executing"
    )
    if not already_queued_on_resume:
        enqueue_contact(
            session_id, phone=profile["phone"], name=profile.get("name"),
            email=profile.get("email"), authorized=True,
        )
    session_service.mark_consultation_requested(session_id)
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
