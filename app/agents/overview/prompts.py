"""
Prompts, constants, and templates for Overview Agent (Universal Knowledge Agent).
Phụ trách giải đáp toàn diện tri thức Rentzy từ Qdrant (thương hiệu, showroom, chính sách thuê/cọc/đổi trả/hàng nhập mới, membership).
"""

from typing import Any, Dict, List, Optional
from app.services.llm_prompt import build_agent_contents

SHOWROOM_ADDRESS = "51 đường số 41, phường Khánh Hội, TP. Hồ Chí Minh"
HOTLINE_NUMBER = "0798969040"
SHOWROOM_MAPS_URL = "https://maps.app.goo.gl/ShHNabftWGUSmy6N6"
MEMBERSHIP_REGISTER_URL = "https://rentzy.vn/member-ship/"

# Sub-intent descriptions
OVERVIEW_SUB_INTENTS: Dict[str, str] = {
    "brand_intro":         "Hỏi Rentzy là gì, giới thiệu thương hiệu và dịch vụ",
    "showroom_address":    "Hỏi địa chỉ showroom, nơi thử đồ, cửa hàng ở đâu",
    "hotline_contact":     "Hỏi số điện thoại hotline, thông tin liên hệ nhanh",
    "business_model":      "Hỏi mô hình thuê đồ, lý do nên thuê đồ, tủ đồ thời trang",
    "deposit_policy":      "Quy định đặt cọc, cọc CCCD hoặc tiền mặt, hủy cọc đổi mẫu",
    "deposit_refund":      "Thời gian và chính sách hoàn trả tiền cọc sau khi trả đồ",
    "rental_pricing":      "Bảng giá thuê đồ, thời gian thuê tiêu chuẩn và phí trễ hạn",
    "receive_and_return":  "Quy trình giao nhận đồ, kiểm tra đồ, bồi thường hư hại và trả đồ không cần giặt",
    "brand_import_policy": "Chính sách cho thuê hàng nhập mới gửi trực tiếp từ hãng",
    "membership_info":     "Thông tin các gói hội viên Membership và quyền lợi",
    "general":             "Hỏi chung về thông tin và chính sách Rentzy",
}

# Sub-intent task focus guidance for LLM
OVERVIEW_SUB_INTENT_FOCUS: Dict[str, str] = {
    "brand_intro": (
        "Hãy giới thiệu súc tích Rentzy là nền tảng cho thuê thời trang cao cấp & tủ đồ chia sẻ thông minh cho phái đẹp. "
        "Nêu rõ các giá trị cốt lõi: tiết kiệm chi phí, luôn đổi mới phong cách, không lo chật tủ đồ. "
        "TUYỆT ĐỐI KHÔNG tự ý đưa hotline hay địa chỉ showroom ra vì khách không hỏi."
    ),
    "showroom_address": (
        f"Khách hàng hỏi địa chỉ showroom. Hãy trả lời RÕ RÀNG địa chỉ Showroom của Rentzy:\n"
        f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}\n"
        "Mời Nàng ghé showroom thử đồ trực tiếp. Tuyệt đối không chèn thêm link URL Google Maps vì giao diện đã có sẵn nút bấm chỉ đường trực tiếp."
    ),
    "hotline_contact": (
        f"Khách hàng hỏi thông tin liên hệ / hotline. Hãy cung cấp Hotline CSKH & tư vấn của Rentzy:\n"
        f"- Hotline: {HOTLINE_NUMBER}\n"
        f"- Địa chỉ Showroom: {SHOWROOM_ADDRESS}"
    ),
    "business_model": (
        "Hãy giải thích mô hình thuê váy/trang phục tiệc của Rentzy qua các bước tiện lợi:\n"
        "1. **Chọn mẫu & Đặt lịch:** Chọn đầm yêu thích online hoặc ghé showroom thử đồ trực tiếp.\n"
        "2. **Tỏa sáng trong sự kiện:** Nhận đồ tận nơi, mặc đẹp với gói tiêu chuẩn 3 ngày 2 đêm.\n"
        "3. **Hoàn trả thảnh thơi:** Trả đồ cho shipper hoặc tại showroom, Rentzy lo trọn gói khâu giặt ủi.\n"
        "Lưu ý: Nàng hoàn toàn không cần giặt hấp trước khi trả đồ."
    ),
    "deposit_policy": (
        "Khách hàng hỏi về chính sách đặt cọc. Dựa vào [Thông tin chính thức Rentzy], hãy giải thích rõ:\n"
        "- Hình thức cọc linh hoạt: Có thể cọc bằng tiền mặt hoặc giữ CCCD bản gốc.\n"
        "- Mức cọc: Tùy theo mẫu đầm/trang phục.\n"
        "- Quy định hủy cọc / đổi mẫu nếu có trong tài liệu."
    ),
    "deposit_refund": (
        "Khách hàng hỏi về thời gian/điều kiện hoàn cọc. Dựa vào [Thông tin chính thức Rentzy], hãy giải thích:\n"
        "- Thời gian hoàn cọc: Trong vòng 24h sau khi Rentzy nhận lại đồ và kiểm tra hoàn tất.\n"
        "- Phương thức: Chuyển khoản trực tiếp vào tài khoản ngân hàng của Nàng."
    ),
    "rental_pricing": (
        "Khách hàng hỏi về bảng giá thuê, thời gian thuê hoặc phí trễ hạn. "
        "Dựa vào [Thông tin chính thức Rentzy], nêu rõ gói thuê tiêu chuẩn 3 ngày 2 đêm và quy định tính phí phát sinh."
    ),
    "receive_and_return": (
        "Khách hàng hỏi về quy trình nhận, đổi trả hoặc giặt ủi. "
        "Dựa vào [Thông tin chính thức Rentzy], nêu rõ Nàng KHÔNG CẦN giặt ủi trước khi trả, quy định thử đồ khi nhận và quy chế đền bù hư hỏng nếu có."
    ),
    "brand_import_policy": (
        "Khách hàng hỏi về chính sách Hàng nhập mới gửi trực tiếp từ hãng. "
        "Dựa vào [Thông tin chính thức Rentzy], giải thích chi tiết quy trình thuê đồ mới từ hãng, thời gian giao nhận, điều kiện đổi mẫu và kiểm tra đồ."
    ),
    "membership_info": (
        "Khách hàng hỏi về các gói Membership / Hội viên Rentzy. "
        "Dựa vào [Thông tin chính thức Rentzy], hãy phân loại và trình bày đầy đủ các gói thành viên cùng toàn bộ quyền lợi nổi bật.\n"
        "[Quy tắc phân nhóm phân cấp tự nhiên]:\n"
        "- Tổ chức câu trả lời theo đúng các Nhóm gói chính có trong tài liệu. Mỗi nhóm chính đánh số thứ tự và in đậm trên một dòng riêng (ví dụ: '1. **Gói Bạn Thân**', '2. **Gói Hợp Tác**', '3. **Gói Thiết Kế Riêng**').\n"
        "- Bên dưới mỗi nhóm chính, liệt kê chi tiết từng gói con bằng dấu gạch đầu dòng con thụt lề (`  - Gói...: ...`).\n"
        "- [Quy tắc loại bỏ mục dẫn dắt trùng lặp]: Nếu trong tài liệu xuất hiện mục chỉ mang tính ghi chú dẫn dắt, không có mức giá độc lập (ví dụ mục ghi 'Gói Special' chuyển tiếp sang các gói thiết kế theo nhu cầu), hãy LOẠI BỎ mục đó để tránh trùng lặp với nhóm Gói Thiết Kế Riêng đã liệt kê riêng biệt.\n"
        "- [Quy tắc trích xuất số liệu kiệt cùng]: Đối với từng gói con, BẮT BUỘC phải trích xuất đầy đủ tất cả các thông số có trong bảng quyền lợi tài liệu: tỷ lệ % giảm giá trên giá thuê gốc, giá trị voucher tặng kèm, chính sách miễn cọc, quyền lợi mượn phụ kiện, số ngày hỗ trợ du lịch (nếu có) và thời hạn sử dụng gói. TUYỆT ĐỐI KHÔNG tóm tắt sơ sài hoặc bỏ sót các số liệu này khi tài liệu có bảng chi tiết.\n"
        "- Khi khách hỏi lọc gói theo mức giá (ví dụ dưới/trên X triệu), BẮT BUỘC rà soát toàn bộ các nhóm gói trong tài liệu để liệt kê chính xác tất cả các gói thỏa mãn.\n"
        "- TUYỆT ĐỐI KHÔNG xuất dạng bảng Markdown (|---|---|) và TUYỆT ĐỐI KHÔNG xuất đường dẫn link website (https://...)."
    ),
    "general": (
        "Hãy dựa sát vào [Thông tin chính thức Rentzy] để giải đáp câu hỏi của khách hàng một cách ngắn gọn, chính xác, súc tích và thân thiện nhất. "
        "TUYỆT ĐỐI KHÔNG tự ý đưa hotline hay địa chỉ showroom ra trừ khi khách hàng có yêu cầu trực tiếp."
    ),
}

OVERVIEW_FALLBACK_REPLY = (
    "Dạ Rentzy là dịch vụ cho thuê thời trang cao cấp với hàng ngàn mẫu váy tiệc, đầm dạ hội sang trọng. "
    f"Nàng có thể liên hệ Hotline {HOTLINE_NUMBER} hoặc ghé Showroom tại {SHOWROOM_ADDRESS} để được tư vấn chu đáo nhất ạ!"
)


def build_overview_prompt(
    context_str: str,
    message: str,
    sub_intent: str,
    is_first_turn: bool = True,
    focused_product: Optional[Dict[str, Any]] = None,
    chat_history: Optional[List[Dict[str, str]]] = None,
    contact_verified: bool = False,
) -> str:
    """Package policy evidence and user context without granting them authority."""
    message_lower = message.lower()
    refers_to_product = any(phrase in message_lower for phrase in (
        "mẫu này", "mẫu đó", "mẫu vừa", "mẫu đầu", "váy này", "váy đó",
        "đầm này", "đầm đó", "chiếc này", "sản phẩm này", "sản phẩm đó",
    ))
    return build_agent_contents(
        question=message, sub_intent=sub_intent, history=chat_history,
        retrieved=context_str, products=[focused_product] if focused_product and refers_to_product else [],
        contact_verified=contact_verified,
    )
