"""Channel-neutral contact capture for conversational identity upgrades."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Dict, Optional, Tuple

from app.core.contact_policy import requires_verified_identity
from app.core.pii import normalize_vietnam_phone


PHONE_CANDIDATE_RE = re.compile(
    # Deliberately include the adjacent 9/11-digit local forms so the
    # backend can reject them explicitly instead of silently ignoring them.
    r"(?<!\d)(?:\+?84|0)(?:[\s.()_-]*\d){8,10}(?!\d)"
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
EXPLICIT_NAME_RE = re.compile(
    r"(?:^|[,;\n])\s*(?:họ\s*(?:và|&)\s*tên|họ\s*tên|"
    r"tên\s+(?:của\s+)?(?:tôi|mình|em)|tên|"
    r"tôi\s+tên|mình\s+tên|em\s+tên|chị\s+tên|anh\s+tên|"
    r"tôi\s+là|mình\s+là|em\s+là)\s*(?:là|:|-)?\s*"
    r"(?P<name>[^,;\n]+)",
    re.IGNORECASE,
)
CONTACT_LABEL_RE = re.compile(
    r"\b(?:số\s*điện\s*thoại|điện\s*thoại|sđt|phone|email|mail)\s*(?:là|:|-)?\s*",
    re.IGNORECASE,
)
NAME_LABEL_RE = re.compile(
    r"^(?:họ\s*(?:và|&)\s*tên|họ\s*tên|tên|tôi\s+tên|mình\s+tên|em\s+tên)"
    r"\s*(?:là|:|-)?\s*",
    re.IGNORECASE,
)
NON_NAME_REPLY_RE = re.compile(
    r"\b(?:tôi|mình|em|muốn|cần|thuê|tìm|đặt|giữ|xem|hỏi|giá|mẫu|váy|đầm|sản\s+phẩm)\b",
    re.IGNORECASE,
)
def normalize_phone(value: Optional[str]) -> Optional[str]:
    """Backward-compatible contact helper using the shared phone contract."""
    return normalize_vietnam_phone(value)


def requires_identity(message: str) -> bool:
    """Legacy/fallback policy helper; primary natural requests use the LLM."""
    return requires_verified_identity(message)


def _clean_name(value: Optional[str]) -> Optional[str]:
    candidate = " ".join(str(value or "").strip(" ,.;:-").split())
    candidate = NAME_LABEL_RE.sub("", candidate).strip(" ,.;:-")
    if not 2 <= len(candidate) <= 80:
        return None
    words = candidate.split()
    if not 1 <= len(words) <= 8:
        return None
    if any(char.isdigit() for char in candidate):
        return None
    if not all(char.isalpha() or char in " '-" for char in candidate):
        return None
    return candidate


def _extract_name(
    message: str,
    *,
    phone_match: Optional[re.Match[str]],
    email_match: Optional[re.Match[str]],
    expect_name: bool,
) -> Optional[str]:
    explicit = EXPLICIT_NAME_RE.search(message)
    if explicit:
        raw_name = explicit.group("name")
        raw_name = PHONE_CANDIDATE_RE.sub(" ", raw_name)
        raw_name = EMAIL_RE.sub(" ", raw_name)
        raw_name = CONTACT_LABEL_RE.sub(" ", raw_name)
        if NON_NAME_REPLY_RE.search(raw_name):
            return None
        return _clean_name(raw_name)

    # A compact "Name + phone/email" reply is common on social channels.
    # Only infer the unlabeled remainder when it carries another contact field,
    # or when the previous bot turn explicitly requested the name alone.
    if phone_match or email_match or expect_name:
        remainder = PHONE_CANDIDATE_RE.sub(" ", message)
        remainder = EMAIL_RE.sub(" ", remainder)
        remainder = CONTACT_LABEL_RE.sub(" ", remainder)
        if NON_NAME_REPLY_RE.search(remainder):
            return None
        return _clean_name(remainder)
    return None


@dataclass(frozen=True)
class ContactCaptureResult:
    profile: Dict[str, Optional[str]]
    detected_fields: Tuple[str, ...]
    missing_fields: Tuple[str, ...]
    invalid_phone: bool = False

    @property
    def detected(self) -> bool:
        return bool(self.detected_fields or self.invalid_phone)

    @property
    def complete(self) -> bool:
        return not self.missing_fields


def capture_contact(
    message: str,
    *,
    existing_profile: Optional[Dict[str, Any]] = None,
    capture_pending: bool = False,
) -> ContactCaptureResult:
    """Extract contact fields without treating arbitrary numbers as phones."""
    profile: Dict[str, Optional[str]] = {
        "name": None,
        "phone": None,
        "email": None,
    }
    for field in profile:
        value = (existing_profile or {}).get(field)
        profile[field] = str(value).strip() if value else None

    raw_phone_match = PHONE_CANDIDATE_RE.search(message or "")
    phone = normalize_phone(raw_phone_match.group(0)) if raw_phone_match else None
    invalid_phone = bool(raw_phone_match and not phone)
    email_match = EMAIL_RE.search(message or "")
    email = email_match.group(0).strip() if email_match else None
    expect_name = capture_pending and not profile.get("name")
    name = _extract_name(
        message or "",
        phone_match=raw_phone_match,
        email_match=email_match,
        expect_name=expect_name,
    )

    detected = []
    for field, value in (("name", name), ("phone", phone), ("email", email)):
        if value:
            profile[field] = value
            detected.append(field)

    missing = tuple(field for field in ("name", "phone") if not profile.get(field))
    return ContactCaptureResult(
        profile=profile,
        detected_fields=tuple(detected),
        missing_fields=missing,
        invalid_phone=invalid_phone,
    )


def build_contact_prompt(result: ContactCaptureResult) -> str:
    if result.invalid_phone and "phone" in result.missing_fields:
        return (
            "Số điện thoại Nàng vừa gửi chưa đúng định dạng.\n\n"
            "• Vui lòng nhập đủ 10 số\n"
            "• Bắt đầu bằng số 0\n\n"
            "Nàng gửi lại số điện thoại giúp Rentzy nhé ạ."
        )
    if result.missing_fields == ("name", "phone"):
        return (
            "Để Rentzy tiếp tục hỗ trợ, Nàng gửi giúp:\n\n"
            "• Họ và tên\n"
            "• Số điện thoại (đủ 10 số, bắt đầu bằng 0)\n"
            "• Email (không bắt buộc)\n\n"
            "Nàng có thể gửi họ tên và số điện thoại trong cùng một tin nhắn nhé ạ."
        )
    if "name" in result.missing_fields:
        return (
            "Rentzy đã nhận được số điện thoại.\n\n"
            "Nàng gửi thêm họ và tên để Rentzy tiếp tục hỗ trợ nhé ạ."
        )
    if "phone" in result.missing_fields:
        return (
            "Rentzy đã nhận được họ tên.\n\n"
            "Nàng gửi thêm số điện thoại gồm 10 số, bắt đầu bằng số 0 nhé ạ."
        )
    return ""
