"""Public backend action results supplied to the conversational writer."""

from __future__ import annotations

from typing import Any, Mapping

from app.services.consultation_sla import consultation_follow_up
from app.services.product_fact_response import build_product_facts


def action_result_evidence(action_name: str, result: Any) -> dict[str, Any]:
    data = dict(getattr(result, "data", None) or {})
    status = getattr(result, "status", "failed")
    if action_name in {"offer_visual_contact", "request_consultation"} and status == "success":
        data["consultation_follow_up"] = consultation_follow_up()
    if isinstance(data.get("address"), str):
        data["showroom_address"] = data.pop("address")
    actions = list(getattr(result, "actions", None) or [])
    for action in actions:
        if isinstance(action, Mapping) and action.get("type") == "open_map" and action.get("address"):
            data.setdefault("showroom_address", action["address"])
    response_mode = getattr(result, "response_mode", "llm")
    evidence = {
        "kind": "action_result", "action_name": action_name,
        "status": status,
        "response_code": getattr(result, "response_code", "ACTION_REJECTED"),
        "missing_fields": list(getattr(result, "missing_fields", None) or []),
        "data": data, "available_actions": actions,
        "response_mode": response_mode,
    }
    template_reply = str(getattr(result, "reply_message", "") or "").strip()
    if response_mode == "template" and template_reply:
        evidence["template_reply"] = template_reply
    return evidence


def contact_recorded_evidence(masked_phone: str | None = None) -> dict[str, Any]:
    """Describe a persisted consultation contact without exposing customer PII."""
    evidence: dict[str, Any] = {
        "kind": "identity_result",
        "status": "contact_recorded",
        "follow_up_status": "queued_for_consultation",
        "consultation_follow_up": consultation_follow_up(),
    }
    if masked_phone:
        evidence["masked_phone"] = masked_phone
    return evidence


def selected_product_facts(session: Any, action_evidence: Mapping[str, Any]) -> dict[str, Any] | None:
    """Load catalog facts for the exact product selected by a consultation action."""
    if action_evidence.get("kind") != "action_result" or action_evidence.get("action_name") not in {
        "offer_visual_contact", "request_consultation",
    }:
        return None
    data = action_evidence.get("data")
    product = data.get("product") if isinstance(data, Mapping) else None
    if not isinstance(product, Mapping):
        return None
    product_id = str(product.get("product_id") or "").strip()
    if not product_id:
        return None

    displayed = None
    for context in reversed(list(getattr(session, "product_contexts", None) or [])):
        for item in context.get("products", []) if isinstance(context, Mapping) else []:
            if isinstance(item, Mapping) and str(item.get("product_id") or "") == product_id:
                displayed = dict(item)
                break
        if displayed is not None:
            break
    if displayed is None:
        for search in reversed(list(getattr(session, "visual_searches", None) or [])):
            if not isinstance(search, Mapping):
                continue
            for item in list(search.get("products") or []) + list(search.get("recommendations") or []):
                if isinstance(item, Mapping) and str(item.get("product_id") or "") == product_id:
                    displayed = dict(item)
                    break
            if displayed is not None:
                break
    displayed = displayed or dict(product)
    displayed["product_id"] = product_id
    displayed["name"] = displayed.get("name") or product.get("name") or product_id

    # Consultation selection uses only the identity/card already displayed.
    # Product facts are a separate Product Graph task and must pass through
    # get_product_detail rather than being fetched as hidden enrichment here.
    facts = build_product_facts([displayed], {product_id: None}, ["price", "size"])
    has_business_fact = bool(facts and (
        facts[0].get("price_current")
        or facts[0].get("price_displayed")
        or facts[0].get("sizes_current")
        or facts[0].get("sizes_displayed")
    ))
    return {
        "kind": "product_facts",
        "status": "found" if has_business_fact else "identity_only",
        "facts": facts,
        "requested_fields": [],
        "purpose": "consultation_selection",
    }
