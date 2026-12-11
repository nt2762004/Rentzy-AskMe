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
    r"(?:(?:toi|minh|em)\s+)?(?:cho\s+)?(?:xin|gui|mo)\s+(?:bieu\s+mau|form)(?:\s+(?:lien\s+he|tu\s+van|dang\s+ky))?|"
    r"duoc|ok|oke|co|vang|da)(?:\s+(?:a|nhe|nha))?$"
)
_DECLINE = re.compile(
    r"^(?:khong|khong can|chua can|thoi|de sau|khong can tu van|chua can tu van|"
    r"khong cam on|thoi cam on|de luc khac)(?: dau| nhe| nha| a)?$"
)
_OTHER_MEMBERSHIP_RE = re.compile(
    r"\b(?:"
    r"(?:con|co|khong\s+con|khong\s+co|het|them)\s+(?:goi|chuong\s+trinh|lua\s+chon)(?:\s+uu\s+dai|\s+hoi\s+vien|\s+thanh\s+vien)?\s+(?:nao\s+)?(?:khac(?!\s+nhau)|nua|moi)\b|"
    r"ngoai\s+(?:cac|nhung|may|nhieu)?\s*(?:goi|muc|lua\s+chon)\b[^\n]{0,30}\b(?:con|co|nao\s+khac|nua)\b|"
    r"chi\s+co\s+(?:vay|nhieu\s+do|may\s+goi\s+nay|tung\s+ay|cac\s+goi\s+nay|the)\s+(?:thoi|a|ha|nhi)?|"
    r"(?:goi|muc)\s+(?:nao\s+)?khac(?!\s+nhau)\s+(?:khong|nua\s+khong|nua\s+a|khong\s+a)"
    r")\b",
    re.IGNORECASE,
)


def is_asking_other_membership_options(message: str) -> bool:
    """Return True when the customer asks whether other packages exist beyond the listed ones."""
    normalized = normalize_text(message or "")
    if not normalized or len(normalized) > 160:
        return False
    return bool(_OTHER_MEMBERSHIP_RE.search(normalized))


def has_recent_membership_reply(chat_history: Sequence[Any] | None) -> bool:
    """Return True if a recent assistant turn already listed Rentzy membership packages."""
    for msg in reversed(list(chat_history or [])[-6:]):
        role = msg.get("role") if isinstance(msg, Mapping) else getattr(msg, "role", None)
        if str(role or "").lower() != "assistant":
            continue
        raw_content = msg.get("content") if isinstance(msg, Mapping) else getattr(msg, "content", None)
        content = normalize_text(str(raw_content or ""))
        if not content:
            continue
        if "goi" in content and any(marker in content for marker in ("000", "special", "uu dai", "membership")):
            return True
    return False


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
