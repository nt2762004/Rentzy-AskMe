"""Structured backend action handlers owned by the Support Agent."""

from __future__ import annotations

from app.agents.support.contact import (
    build_call_support_action,
    build_open_zalo_action,
)
from app.core.actions import ActionResult
from app.core.tools import EmptyToolInput, ToolExecutionContext


def handle_get_support_hotline(
    context: ToolExecutionContext,
    tool_input: EmptyToolInput,
) -> ActionResult:
    del context, tool_input
    return ActionResult(
        status="success",
        response_code="SUPPORT_HOTLINE_READY",
        reply_message="Bạn có thể gọi hotline Rentzy bằng nút bên dưới.",
        actions=[build_call_support_action()],
        action_name="get_support_hotline",
    )


def handle_get_zalo_support(
    context: ToolExecutionContext,
    tool_input: EmptyToolInput,
) -> ActionResult:
    del context, tool_input
    return ActionResult(
        status="success",
        response_code="SUPPORT_ZALO_READY",
        reply_message="Bạn có thể liên hệ Rentzy qua Zalo bằng nút bên dưới.",
        actions=[build_open_zalo_action()],
        action_name="get_zalo_support",
    )


def handle_request_consultation(
    context: ToolExecutionContext,
    tool_input: EmptyToolInput,
) -> ActionResult:
    from app.services.consultation_export import enqueue_contact
    from app.services.session import session_service

    # The action workflow has already verified the session identity. Persist
    # the handoff before returning a success result to the customer.
    del tool_input
    session_id = context.session_id
    session = session_service.get_session(session_id)
    profile = context.verified_identity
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
    return ActionResult(
        status="success",
        response_code="CONSULTATION_RECORDED_IN_SESSION",
        data={"recorded_in_session": True},
        reply_message="",
        actions=[build_call_support_action()],
        action_name="request_consultation",
    )
