"""Public backend action results supplied to the conversational writer."""

from __future__ import annotations

from typing import Any, Mapping


def action_result_evidence(action_name: str, result: Any) -> dict[str, Any]:
    data = dict(getattr(result, "data", None) or {})
    if isinstance(data.get("address"), str):
        data["showroom_address"] = data.pop("address")
    actions = list(getattr(result, "actions", None) or [])
    for action in actions:
        if isinstance(action, Mapping) and action.get("type") == "open_map" and action.get("address"):
            data.setdefault("showroom_address", action["address"])
    return {
        "kind": "action_result", "action_name": action_name,
        "status": getattr(result, "status", "failed"),
        "response_code": getattr(result, "response_code", "ACTION_REJECTED"),
        "missing_fields": list(getattr(result, "missing_fields", None) or []),
        "data": data, "available_actions": actions,
    }
