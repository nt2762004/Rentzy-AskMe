"""
Prompts, constants, and templates for Support Agent.
"""

from typing import Dict, List, Optional, Any

from app.agents.support.contact import SUPPORT_PHONE as HOTLINE_NUMBER

SHOWROOM_ADDRESS = "51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh"
SUPPORT_HOURS = "09:00 - 21:00 (Tất cả các ngày trong tuần)"
ZALO_URL = "https://zalo.me/0798969040"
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
        "Hướng dẫn khách có thể gọi trực tiếp hoặc nhấn nút Chat Zalo bên dưới để được giải đáp tức thì."
    ),
    "human_agent": (
        f"Hãy thông báo sẵn sàng kết nối với chuyên viên tư vấn của Rentzy qua:\n"
        f"- Hotline: {HOTLINE_NUMBER}\n"
        f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}\n"
        "Nhắc khách có thể gọi Hotline hoặc nhấn nút Chat Zalo ngay bên dưới để gặp trực tiếp nhân viên tư vấn."
    ),
    "order_support": (
        "Hãy hướng dẫn khách tra cứu đơn hàng qua các phương thức hỗ trợ:\n"
        f"1. **Qua Hotline CSKH:** Gọi {HOTLINE_NUMBER} và cung cấp Mã đơn hàng hoặc Số điện thoại đặt đồ.\n"
        "2. **Qua Chat Zalo:** Nhấn nút Chat Zalo bên dưới để nhân viên kiểm tra lịch trình giao nhận ngay lập tức.\n"
        "Lưu ý: Chuẩn bị sẵn số điện thoại đặt hàng để được hỗ trợ nhanh nhất."
    ),
    "complaint": (
        "Hãy thể hiện sự đồng cảm, lịch sự và lắng nghe phản ánh của khách qua các kênh ưu tiên:\n"
        f"1. **Hotline xử lý khẩn cấp:** Gọi ngay {HOTLINE_NUMBER} để gặp nhân viên hỗ trợ trực tiếp.\n"
        "2. **Kênh Chat Zalo:** Nhấn nút Chat Zalo bên dưới để gửi hình ảnh sự cố và đổi mẫu nhanh chóng.\n"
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
    f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}\n\n"
    "Hoặc Nàng có thể nhấn nút Chat Zalo ngay bên dưới để gặp nhân viên hỗ trợ nhé!"
)


def build_support_prompt(
    context_str: str,
    message: str,
    sub_intent: str,
    is_first_turn: bool = True,
    chat_history: Optional[List[Dict[str, str]]] = None,
) -> str:
    """
    Tạo prompt chuẩn cho Support Agent có kèm lịch sử hội thoại gần đây.
    """
    focus = SUPPORT_SUB_INTENT_FOCUS.get(sub_intent, SUPPORT_SUB_INTENT_FOCUS["general"])

    greeting_instruction = (
        "- Đây là lượt trao đổi TIẾP THEO trong phiên hội thoại. TUYỆT ĐỐI KHÔNG mở đầu bằng câu chào hỏi (như 'Chào Nàng,', 'Dạ chào Nàng,', 'Rentzy xin chào Nàng,'). Hãy trả lời trực tiếp vào nội dung câu hỏi."
        if not is_first_turn
        else "- Nếu mở đầu bằng lời chào, chỉ chào ngắn gọn 1 lần ở đầu câu (ví dụ 'Chào Nàng,')."
    )

    history_section = ""
    if chat_history and len(chat_history) > 0:
        clean_msgs = list(chat_history)
        if clean_msgs and clean_msgs[-1].get("content") == message:
            clean_msgs = clean_msgs[:-1]
        if clean_msgs:
            h_lines = ["\n[Toàn bộ lịch sử hội thoại trong phiên]:"]
            for m in clean_msgs:
                role_label = "Khách hàng" if m.get("role") == "user" else "Rentzy"
                h_lines.append(f"{role_label}: {m.get('content', '')}")
            history_section = "\n".join(h_lines) + "\n"

    return (
        "Bạn là Trợ lý AI AskMe của thương hiệu thời trang Rentzy — chuyên viên Hỗ trợ & Chăm sóc khách hàng (Support Agent).\n\n"
        f"[Nhiệm vụ chính]: {focus}\n\n"
        "[Yêu cầu phong cách & Trình bày]:\n"
        "- Xưng 'Rentzy' hoặc 'mình', gọi khách là 'Nàng'.\n"
        f"{greeting_instruction}\n"
        "- Trả lời NGẮN GỌN, TẬN TÂM, ĐI THẲNG VÀO GIẢI PHÁP.\n"
        "- Phân cấp rõ ràng giữa Ý chính và Ý con/Tiểu mục:\n"
        "  + Tiêu đề kênh/bước chính: Đánh số in đậm, ví dụ '1. **...**', '2. **...**'.\n"
        "  + Chi tiết bên dưới: Thụt đầu dòng 2 khoảng trắng và dùng gạch ngang, ví dụ '  - ...'.\n"
        "  + Lưu ý quan trọng: Đặt riêng trên một dòng với cú pháp 'Lưu ý: ...'.\n"
        "- TUYỆT ĐỐI KHÔNG gộp phẳng tất cả tiêu đề và ý con thành cùng một danh sách gạch đầu dòng ngang hàng.\n"
        "- Nếu khách hàng hỏi lại nội dung vừa trao đổi hoặc câu hỏi ở lượt trước, hãy dựa vào [Lịch sử hội thoại gần đây] để trả lời chính xác, trung thực, không tự bịa đặt thông tin chưa trao đổi.\n"
        "- BẮT BUỘC chỉ liệt kê 2 kênh liên hệ trên từng dòng riêng khi cung cấp liên hệ:\n"
        f"  - Hotline: {HOTLINE_NUMBER}\n"
        f"  - Địa chỉ Showroom: {SHOWROOM_ADDRESS}\n"
        "- Tuyệt đối KHÔNG viết đường link hay dòng 'Zalo hỗ trợ' trong văn bản (vì giao diện đã có sẵn nút bấm Chat Zalo ngay bên dưới).\n"
        "- Tuyệt đối không dùng các icon lấp lánh rườm rà (✨, emoji trang trí không cần thiết, icon đèn).\n\n"
        f"{history_section}"
        f"[Thông tin chính thức Rentzy]:\n{context_str}\n\n"
        f"[Câu hỏi của khách hàng]: \"{message}\"\n"
    )
