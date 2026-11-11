"""
Module bảo mật và ẩn danh hóa thông tin cá nhân (PII Masking).
Tuân thủ Nghị định 13/2023/NĐ-CP và nguyên tắc bảo vệ quyền riêng tư dữ liệu:
- Tuyệt đối không gửi số điện thoại hoặc email gốc chưa qua che giấu tới các LLM của bên thứ ba.
- Giữ thông tin nhạy cảm thật trong bộ nhớ Redis nội bộ an toàn.
"""

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional


VERIFIED_CONTACT_AUTHORITY = (
    "[TRẠNG THÁI HỆ THỐNG] Thông tin liên hệ của khách đã được backend xác nhận "
    "và lưu thành công. Không kiểm tra, suy đoán hoặc bình luận lại về tính hợp lệ "
    "của số điện thoại; hãy tiếp tục xử lý yêu cầu của khách."
)


def normalize_vietnam_phone(phone: Optional[str]) -> Optional[str]:
    """Normalize a supported Vietnamese phone number to the local 10-digit form."""
    if phone is None:
        return None

    raw = str(phone).strip()
    if not raw:
        return None

    digits = re.sub(r"\D", "", raw)
    if digits.startswith("84") and len(digits) == 11:
        digits = "0" + digits[2:]

    return digits if re.fullmatch(r"0\d{9}", digits) else None


def mask_phone(phone: Optional[str]) -> str:
    """
    Ẩn các chữ số ở giữa của số điện thoại.
    Ví dụ:
      '0912345678' -> '0912***678'
      '+84912345678' -> '+84912***678'
      '0912.345.678' -> '0912***678'
    """
    if not phone:
        return ""

    raw_clean = re.sub(r"[\s.\-_()]", "", str(phone).strip())

    # Trường hợp số điện thoại Việt Nam 10 chữ số bắt đầu bằng 0
    if re.match(r"^0\d{9}$", raw_clean):
        return f"{raw_clean[:4]}***{raw_clean[-3:]}"

    # Trường hợp số điện thoại quốc tế +84 (11-12 ký tự)
    if re.match(r"^\+84\d{9}$", raw_clean):
        return f"{raw_clean[:6]}***{raw_clean[-3:]}"

    # Trường hợp số điện thoại thông thường dài hơn 7 ký tự
    if len(raw_clean) >= 7:
        prefix_len = 3 if len(raw_clean) <= 8 else 4
        suffix_len = 3
        return f"{raw_clean[:prefix_len]}***{raw_clean[-suffix_len:]}"

    # Fallback cho chuỗi quá ngắn
    return "***[ẩn SĐT]***"


def mask_email(email: Optional[str]) -> str:
    """
    Ẩn phần lớn tên tài khoản email, giữ ký tự đầu/cuối và domain.
    Ví dụ:
      'linh.nguyen@gmail.com' -> 'l***n@gmail.com'
      'ab@rentzy.vn' -> 'a***b@rentzy.vn'
      'a@gmail.com' -> 'a***@gmail.com'
    """
    if not email or "@" not in str(email):
        return ""

    email_clean = str(email).strip()
    parts = email_clean.split("@", 1)
    user_part = parts[0]
    domain_part = parts[1]

    if len(user_part) <= 1:
        masked_user = f"{user_part}***"
    elif len(user_part) == 2:
        masked_user = f"{user_part[0]}***{user_part[-1]}"
    else:
        masked_user = f"{user_part[0]}***{user_part[-1]}"

    return f"{masked_user}@{domain_part}"


def mask_pii_in_text(text: str) -> str:
    """
    Tự động quét và ẩn số điện thoại, email xuất hiện ngẫu nhiên trong nội dung tin nhắn.
    Được gọi trước khi đưa nội dung tin nhắn vào prompt của LLM.
    """
    if not text:
        return ""

    # 1. Quét và mask số điện thoại VN có 10 số hoặc dạng quốc tế +84.
    def _replace_phone(match: re.Match) -> str:
        matched_str = match.group(0)
        return mask_phone(matched_str)

    phone_pattern = r"(?<!\d)(?:\+84|0)(?:[\s.()_-]*\d){9}(?!\d)"
    censored_text = re.sub(phone_pattern, _replace_phone, text)

    # 2. Quét và mask email
    def _replace_email(match: re.Match) -> str:
        matched_str = match.group(0)
        return mask_email(matched_str)

    email_pattern = r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    censored_text = re.sub(email_pattern, _replace_email, censored_text)

    return censored_text


def redact_pii_for_llm(text: str) -> str:
    """Remove reusable PII values before text is sent to any external LLM."""
    if not text:
        return ""

    phone_pattern = r"(?<!\d)(?:\+84|0)(?:[\s.()_-]*\d){9}(?!\d)"
    redacted = re.sub(phone_pattern, "[SỐ ĐIỆN THOẠI ĐÃ ẨN]", str(text))
    email_pattern = r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    return re.sub(email_pattern, "[EMAIL ĐÃ ẨN]", redacted)


def sanitize_chat_history_for_llm(
    messages: Iterable[Any],
    *,
    contact_verified: bool = False,
) -> List[Dict[str, Any]]:
    """Build an LLM-safe history without mutating the persisted session."""
    safe_history: List[Dict[str, Any]] = []
    if contact_verified:
        safe_history.append({"role": "system", "content": VERIFIED_CONTACT_AUTHORITY})

    for message in messages:
        if hasattr(message, "model_dump"):
            item = message.model_dump()
        elif isinstance(message, dict):
            item = dict(message)
        else:
            continue
        item["content"] = redact_pii_for_llm(str(item.get("content") or ""))
        safe_history.append(item)
    return safe_history


def get_safe_user_context(user_profile: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Tạo bản sao user_profile an toàn để nhúng vào prompt của LLM:
    - Giữ tên gọi để LLM xưng hô tự nhiên, duyên dáng.
    - Che giấu (mask) toàn bộ số điện thoại và email thật.
    - Cung cấp cờ 'has_contact_info' để LLM biết khách đã để lại liên hệ hay là khách vãng lai (guest).
    """
    if not user_profile:
        return {
            "name": "Nàng",
            "full_name": None,
            "masked_phone": None,
            "masked_email": None,
            "has_contact_info": False,
        }

    raw_name = str(user_profile.get("name") or user_profile.get("full_name") or "").strip()
    raw_phone = str(user_profile.get("phone") or user_profile.get("phone_number") or "").strip()
    raw_email = str(user_profile.get("email") or "").strip()

    has_contact = bool(raw_name and raw_phone)

    # Xử lý tên xưng hô ngắn gọn (ví dụ: 'Nguyễn Mai Linh' -> 'Mai Linh')
    short_name = "Nàng"
    if raw_name:
        name_parts = raw_name.split()
        if len(name_parts) >= 2:
            short_name = " ".join(name_parts[-2:])
        else:
            short_name = raw_name

    return {
        "name": short_name,
        "full_name": raw_name or None,
        "masked_phone": mask_phone(raw_phone) if raw_phone else None,
        "masked_email": mask_email(raw_email) if raw_email else None,
        "has_contact_info": has_contact,
    }


def slugify_vietnamese_name(name: Optional[str]) -> str:
    """
    Chuẩn hóa họ tên tiếng Việt thành slug chữ thường không dấu, nối bằng dấu gạch dưới (_).
    Ví dụ:
        'Ánh' -> 'anh'
        'Nguyễn Thị Ánh' -> 'nguyen_thi_anh'
        'Đỗ Mỹ Linh' -> 'do_my_linh'
    """
    if not name or not str(name).strip():
        return "khach"

    raw = str(name).strip().replace("đ", "d").replace("Đ", "d")
    normalized = unicodedata.normalize("NFKD", raw)
    without_marks = "".join(c for c in normalized if not unicodedata.combining(c))
    text = without_marks.lower().strip()
    # Thay thế các ký tự không phải a-z0-9 thành dấu gạch dưới
    text = re.sub(r"[^a-z0-9]+", "_", text)
    cleaned = text.strip("_")
    return cleaned or "khach"


def generate_named_session_id(name: Optional[str], phone: Optional[str]) -> str:
    """
    Tạo session_id chuẩn theo định dạng Phương án B: {slug_toàn_bộ_họ_tên}_{số_điện_thoại}.
    Ví dụ:
        'Ánh', '0123456789' -> 'anh_0123456789'
        'Nguyễn Thị Ánh', '0123456789' -> 'nguyen_thi_anh_0123456789'
        'Đỗ Mỹ Linh', '0987654321' -> 'do_my_linh_0987654321'
    """
    slug = slugify_vietnamese_name(name)
    clean_phone = re.sub(r"\D", "", str(phone or "").strip())
    if clean_phone.startswith("84") and len(clean_phone) >= 11:
        clean_phone = "0" + clean_phone[2:]

    if not clean_phone:
        return slug

    return f"{slug}_{clean_phone}"

