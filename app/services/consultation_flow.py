"""Backend-owned consultation eligibility and short consent replies."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import re
from typing import Any

from app.services.product_context import normalize_text


_ACCEPT = re.compile(
    r"^(?:(?:da|vang|ok|oke|duoc|dong y|uh|u|yes|co)\s+)?"
    r"(?:dong y|tu van(?: (?:giup|cho) (?:toi|minh|em)| tiep| di| voi)?|"
    r"nho (?:nhan vien )?tu van|lien he(?: (?:giup )?(?:toi|minh|em))?|"
    r"duoc|ok|oke|co|vang|da)(?: a|nhe|nha)?$"
)
_DECLINE = re.compile(
    r"^(?:khong|khong can|chua can|thoi|de sau|khong can tu van|chua can tu van|"
    r"khong cam on|thoi cam on|de luc khac)(?: dau| nhe| nha| a)?$"
)


def consultation_decision(message: str) -> str | None:
    """Interpret only standalone consent/decline while an offer is pending."""
    if "?" in message or len(message) > 100:
        return None
    normalized = normalize_text(message)
    if _DECLINE.fullmatch(normalized):
        return "declined"
    if _ACCEPT.fullmatch(normalized):
        return "accepted"
    return None


def unavailable_reasons(evidence: Sequence[Mapping[str, Any]]) -> list[str]:
    """Report missing authoritative facts, not missing product references."""
    reasons: list[str] = []
    for item in evidence:
        kind = item.get("kind")
        status = item.get("status")
        if kind == "product_facts":
            for fact in item.get("facts") or []:
                fields = fact.get("fields") or []
                if "price" in fields and not (fact.get("price_current") or fact.get("price_displayed")):
                    reasons.append("product_price_unavailable")
                if "size" in fields and not (fact.get("sizes_current") or fact.get("sizes_displayed")):
                    reasons.append("product_size_unavailable")
                if "rental_duration" in fields and fact.get("duration_status") != "verified":
                    reasons.append("product_duration_unavailable")
        elif kind == "overview" and status == "no_evidence":
            reasons.append("knowledge_unavailable")
        elif kind == "support" and item.get("sub_intent") in {"order_support", "complaint"}:
            reasons.append("support_case_unavailable")
        elif kind == "booking" and item.get("chat_feature_status") == "not_available":
            reasons.append("booking_unavailable")
        elif kind == "product_search" and status == "no_result":
            reasons.append("product_not_found")
        elif kind in {"product_image", "visual_search"} and status in {"unavailable", "no_confident_match"}:
            reasons.append("product_image_unavailable")
        elif kind == "service_status" and status in {"task_failed", "evidence_unavailable", "no_evidence"}:
            reasons.append("service_unavailable")
    return list(dict.fromkeys(reasons))


def new_consultation_offer(reasons: Sequence[str]) -> dict[str, Any]:
    return {"reasons": list(reasons), "created_at": datetime.now(timezone.utc).isoformat()}
