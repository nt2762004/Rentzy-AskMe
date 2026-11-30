"""Structured backend actions owned by the Overview Agent."""

from __future__ import annotations

from app.agents.overview.prompts import SHOWROOM_ADDRESS, SHOWROOM_MAPS_URL
from app.core.actions import ActionResult
from app.core.tools import EmptyToolInput, ToolExecutionContext


def handle_get_showroom_address(
    context: ToolExecutionContext,
    tool_input: EmptyToolInput,
) -> ActionResult:
    """Return the authoritative showroom location without another LLM call."""
    del context, tool_input
    return ActionResult(
        status="success",
        response_code="SHOWROOM_ADDRESS_READY",
        data={"address": SHOWROOM_ADDRESS, "map_url": SHOWROOM_MAPS_URL},
        reply_message="",
        actions=[
            {
                "type": "open_map",
                "label": "Chỉ đường Google Maps",
                "address": SHOWROOM_ADDRESS,
                "url": SHOWROOM_MAPS_URL,
            }
        ],
        action_name="get_showroom_address",
    )
