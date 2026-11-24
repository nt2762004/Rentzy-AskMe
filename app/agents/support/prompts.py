"""
Prompts, constants, and templates for Support Agent.
"""

from typing import Dict, List, Optional, Any
from app.services.llm_prompt import build_agent_contents

from app.agents.support.contact import (
    SUPPORT_PHONE as HOTLINE_NUMBER,
    SUPPORT_ZALO_URL as ZALO_URL,
)

SHOWROOM_ADDRESS = "51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh"
SUPPORT_HOURS = "09:00 - 21:00 (Tất cả các ngày trong tuần)"
FANPAGE_URL = "https://facebook.com/rentzy.vn"

# Sub-intent descriptions
SUPPORT_SUB_INTENTS: Dict[str, str] = {
    "hotline_call":   "Khách xin số điện thoại Hotline CSKH để liên hệ trực tiếp",
    "human_agent":    "Khách muốn gặp trực tiếp nhân viên tư vấn / chat với người thật",
    "order_support":  "Khách cần tra cứu, hỗ trợ hoặc kiểm tra đơn hàng thuê",
    "complaint":      "Khách phản ánh sự cố đồ thuê, đổi đồ gấp hoặc khiếu nại dịch vụ",
    "general":        "Các yêu cầu hỗ trợ chung khác",
}

# Sub-intent guidance for LLM
SUPPORT_SUB_INTENT_FOCUS: Dict[str, str] = {
    "hotline_call": (
        f"Hãy cung cấp ngay Hotline hỗ trợ trực tiếp của Rentzy:\n"
        f"- Hotline: {HOTLINE_NUMBER}\n"
        f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}\n"
        "Hướng dẫn khách có thể gọi trực tiếp để được giải đáp."
    ),
    "human_agent": (
        f"Hãy thông báo sẵn sàng kết nối với chuyên viên tư vấn của Rentzy qua:\n"
        f"- Hotline: {HOTLINE_NUMBER}\n"
        f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}\n"
        "Nhắc khách có thể gọi Hotline để gặp trực tiếp nhân viên tư vấn."
    ),
    "order_support": (
        "Hãy hướng dẫn khách tra cứu đơn hàng qua Hotline CSKH:\n"
        f"- Gọi {HOTLINE_NUMBER} và cung cấp Mã đơn hàng hoặc Số điện thoại đặt đồ.\n"
        "Lưu ý: Chuẩn bị sẵn số điện thoại đặt hàng để được hỗ trợ nhanh nhất."
    ),
    "complaint": (
        "Hãy thể hiện sự đồng cảm, lịch sự và hướng dẫn khách qua kênh ưu tiên:\n"
        f"- **Hotline xử lý khẩn cấp:** Gọi ngay {HOTLINE_NUMBER} để gặp nhân viên hỗ trợ trực tiếp.\n"
        "Lưu ý: Rentzy luôn ưu tiên hỗ trợ đổi trang phục mới hoặc xử lý khiếu nại trong thời gian sớm nhất."
    ),
    "general": (
        f"Hãy hỗ trợ giải đáp thắc mắc và cung cấp thông tin liên hệ:\n"
        f"- Hotline: {HOTLINE_NUMBER}\n"
        f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}"
    ),
}

SUPPORT_FALLBACK_REPLY = (
    "Dạ Nàng! Để được hỗ trợ trực tiếp và nhanh nhất từ đội ngũ chăm sóc khách hàng Rentzy, Nàng có thể liên hệ qua:\n\n"
    f"- Hotline: {HOTLINE_NUMBER}\n"
    f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}"
)


def build_support_prompt(
    context_str: str,
    message: str,
    sub_intent: str,
    is_first_turn: bool = True,
    chat_history: Optional[List[Dict[str, str]]] = None,
    contact_verified: bool = False,
) -> str:
    """Package support context and chat history as lower-trust data."""
    return build_agent_contents(
        question=message, sub_intent=sub_intent, history=chat_history,
        retrieved=context_str,
        contact_verified=contact_verified,
    )
