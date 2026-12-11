"""Deterministic backend policy for customer-contact and callback requests."""

import re


_DIRECT_SUPPORT_RE = re.compile(
    r"\b(?:"
    r"(?:liên\s*hệ|kết\s*nối|gặp|nói\s*chuyện|chat|trao\s*đổi)\s*"
    r"(?:trực\s*tiếp\s*)?(?:với\s*)?"
    r"(?:nhân\s*viên|tư\s*vấn(?:\s*viên)?|chuyên\s*viên|sale|cskh|người\s*thật|bộ\s*phận\s*hỗ\s*trợ)"
    r"|(?:cần|muốn|nhờ)\s*(?:được\s*)?(?:nhân\s*viên|tư\s*vấn(?:\s*viên)?|chuyên\s*viên|sale|cskh)\s*"
    r"(?:liên\s*hệ|tư\s*vấn|hỗ\s*trợ|gọi\s*lại)"
    r"|(?:gọi|liên\s*lạc)\s*lại"
    r"|(?:liên\s*hệ|gọi)\s*(?:lại\s*)?(?:cho\s*)?(?:tôi|mình|em)"
    r"|(?<!không\s)(?<!chưa\s)(?:cho\s+(?:(?:tôi|mình|em)\s+)?(?:xin|mở|gửi)|(?:(?:tôi|mình|em)\s+)?(?:xin|muốn\s+xin|muốn\s+nhận|gửi|mở|đưa))\s*(?:cho\s+(?:tôi|mình|em)\s+)?(?:biểu\s*mẫu|form)(?:\s*(?:liên\s*hệ|tư\s*vấn|đăng\s*ký))?"
    r")\b",
    re.IGNORECASE,
)

_PUBLIC_SUPPORT_CONTACT_RE = re.compile(
    r"\b(?:hotline|tổng\s*đài|"
    r"số\s*(?:điện\s*thoại|đt|phone)?\s*(?:của\s*)?(?:rentzy|shop|cửa\s*hàng|cskh)|"
    r"gọi\s*(?:cho|đến)\s*(?:rentzy|shop|cửa\s*hàng|cskh))\b",
    re.IGNORECASE,
)

_PUBLIC_ZALO_REQUEST_RE = re.compile(
    r"\b(?:zalo|chat\s*zalo|nhắn\s*(?:tin\s*)?(?:qua\s*)?zalo|"
    r"liên\s*hệ\s*(?:qua\s*)?zalo|xin\s*(?:link|zalo))\b",
    re.IGNORECASE,
)

_TRANSACTION_CALLBACK_RE = re.compile(
    r"\b(?:giữ\s+(?:đồ|mẫu|váy|đầm)|đặt\s+(?:lịch|thuê)|thuê\s+mẫu|muốn\s+thuê)\b",
    re.IGNORECASE,
)


def is_direct_support_request(message: str) -> bool:
    """Return True when the customer explicitly asks to reach a human advisor."""
    return bool(_DIRECT_SUPPORT_RE.search(message or ""))


def is_public_support_contact_request(message: str) -> bool:
    """Return True when the response should expose official Support Agent channels."""
    return bool(
        is_public_hotline_request(message)
        or is_direct_support_request(message)
    )


def is_public_hotline_request(message: str) -> bool:
    """Return True only for an explicit request for Rentzy's public hotline."""
    return bool(_PUBLIC_SUPPORT_CONTACT_RE.search(message or ""))


def is_public_zalo_request(message: str) -> bool:
    """Return True only when the customer explicitly requests the Zalo channel."""
    return bool(_PUBLIC_ZALO_REQUEST_RE.search(message or ""))


def requires_verified_identity(message: str) -> bool:
    """Return True for actions that require a backend-verified callback identity."""
    return bool(
        _TRANSACTION_CALLBACK_RE.search(message or "")
        or is_direct_support_request(message)
    )
