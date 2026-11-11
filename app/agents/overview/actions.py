"""Structured backend actions owned by the Overview Agent."""

from __future__ import annotations

from typing import Any, Dict

from app.agents.overview.prompts import SHOWROOM_ADDRESS, SHOWROOM_MAPS_URL
from app.core.actions import ActionResult


def handle_get_showroom_address(
    session_id: str,
    arguments: Dict[str, Any],
) -> ActionResult:
    """Return the authoritative showroom location without another LLM call."""
    del session_id, arguments
    return ActionResult(
        status="success",
        response_code="SHOWROOM_ADDRESS_READY",
        data={"address": SHOWROOM_ADDRESS, "map_url": SHOWROOM_MAPS_URL},
        reply_message="Nàng có thể ghé showroom Rentzy theo địa chỉ bên dưới nhé ạ.",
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
