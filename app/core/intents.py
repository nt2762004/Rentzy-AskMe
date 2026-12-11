from enum import Enum
from typing import Dict, List, Any, Optional

class IntentEnum(str, Enum):
    # 4 Core Level-1 Intents + Fallback
    OVERVIEW = "overview"
    PRODUCT = "product"
    BOOKING = "booking"
    SUPPORT = "support"
    FALLBACK = "fallback"

    # Backward-compatible aliases
    RENTZY_OVERVIEW = "overview"
    SHOWROOM_FITTING = "overview"
    DEPOSIT_POLICY = "overview"
    RENTAL_PRICING = "overview"
    RECEIVE_RETURN = "overview"
    DEPOSIT_REFUND = "overview"
    MEMBERSHIP = "overview"
    BRAND_IMPORT_POLICY = "overview"
    PRODUCT_SEARCH = "product"
    PRODUCT_PRICE = "product"
    RENT_OR_LIQUIDATION = "product"
    LIQUIDATION = "product"
    BOOK_RENTAL = "booking"
    ENROLL_MEMBERSHIP = "booking"
    CONTACT_SUPPORT = "support"
    ORDER_SUPPORT = "support"


INTENT_CATALOG: Dict[str, Dict[str, Any]] = {
    IntentEnum.OVERVIEW.value: {
        "title": "Thông tin Rentzy & Chính sách dịch vụ",
        "description": "Toàn bộ thông tin giới thiệu Rentzy, địa chỉ showroom, hotline, mô hình thuê đồ, các chính sách cọc/hoàn cọc/giá thuê/đổi trả/hàng nhập mới từ hãng và thông tin quyền lợi gói hội viên Membership.",
        "keywords": [
            "rentzy là gì", "giới thiệu", "showroom", "địa chỉ", "đặt cọc", "cọc cccd",
            "hoàn cọc", "giá thuê", "bảng giá", "đổi trả", "giặt ủi", "hàng nhập mới",
            "gói thành viên", "membership", "quyền lợi gói", "thử đồ"
        ],
        "examples": [
            "Rentzy là gì và mô hình thế nào?",
            "Showroom của Rentzy ở đâu?",
            "Chính sách đặt cọc CCCD và hoàn cọc thế nào?",
            "Chính sách thuê hàng nhập mới từ hãng là thế nào?",
            "Thời gian thuê tính mấy ngày và phí trễ hạn ra sao?",
            "Quyền lợi của gói hội viên VIP là gì?",
            "Sau khi dùng xong trả đồ có cần mang đi giặt ủi không?"
        ]
    },
    IntentEnum.PRODUCT.value: {
        "title": "Sản phẩm & Tư vấn Stylist",
        "description": "Tra cứu trang phục trong kho, hỏi mẫu váy đầm dạ hội/tiệc cưới, hỏi giá thuê sản phẩm cụ thể, tư vấn chọn size, phối đồ hoặc tư vấn trang phục qua hình ảnh.",
        "keywords": [
            "tìm váy", "đầm dạ hội", "váy cưới", "giá bao nhiêu", "size", "màu đỏ", "màu trắng",
            "màu đen", "thanh lý", "mua thanh lý", "thuê hay mua", "tư vấn mẫu", "gợi ý đầm"
        ],
        "examples": [
            "Tìm cho mình đầm dạ hội màu đỏ size M",
            "Mẫu váy này giá thuê bao nhiêu?",
            "Dùng 1 lần đi tiệc thì nên thuê hay mua thanh lý?",
            "Rentzy có bán đồ thanh lý không bạn, xem đầm thanh lý ở đâu?",
            "Tìm váy trắng dự tiệc cưới dáng dài"
        ]
    },
    IntentEnum.BOOKING.value: {
        "title": "Đặt lịch thuê đồ & Đăng ký gói",
        "description": "Thực hiện đặt lịch giữ đồ, chọn ngày nhận trả, đặt lịch thử đồ hoặc đăng ký kích hoạt gói hội viên Membership.",
        "keywords": [
            "đặt lịch thuê", "book đồ", "thuê chiếc này", "đặt váy này", "giữ mẫu",
            "đăng ký membership", "đăng ký gói", "mua gói vip", "kích hoạt gói"
        ],
        "examples": [
            "Tôi muốn book chiếc váy này vào thứ 7 tuần sau",
            "Cho mình đặt giữ mẫu đầm dạ hội đỏ",
            "Tôi muốn đăng ký gói membership",
            "Làm sao để mua gói hội viên DC3990?"
        ]
    },
    IntentEnum.SUPPORT.value: {
        "title": "Hỗ trợ CSKH & Hotline",
        "description": "Yêu cầu gặp trực tiếp nhân viên tư vấn Sales, số điện thoại hotline, khiếu nại sự cố đồ thuê hoặc tra cứu kiểm tra đơn hàng.",
        "keywords": [
            "gặp nhân viên", "hotline", "cskh", "gặp tư vấn", "gặp người thật", "liên hệ sales",
            "khiếu nại", "sự cố đồ", "kiểm tra đơn", "mã đơn hàng", "chat với sale"
        ],
        "examples": [
            "Cho mình xin số hotline CSKH",
            "Tôi muốn gặp nhân viên tư vấn trực tiếp",
            "Váy bị rách/hỏng khi nhận thì xử lý thế nào?",
            "Tôi muốn kiểm tra trạng thái đơn hàng của mình"
        ]
    },
    IntentEnum.FALLBACK.value: {
        "title": "Ngoài phạm vi Rentzy",
        "description": "Các câu hỏi hoàn toàn không liên quan đến dịch vụ thời trang và cho thuê của Rentzy.",
        "keywords": [
            "thời tiết", "chứng khoán", "tin tức", "bóng đá", "dịch tiếng anh", "viết code", "toán học"
        ],
        "examples": [
            "Hôm nay thời tiết thế nào?",
            "Giá cổ phiếu hôm nay tăng hay giảm?",
            "Dịch bài báo này giúp tôi",
            "Viết code python giúp tôi"
        ]
    }
}

# 1. Từ điển chuẩn hóa từ viết tắt và tiếng lóng thời trang
ABBREVIATION_MAP: Dict[str, str] = {
    "cọc": "đặt cọc",
    "tly": "thanh lý",
    "thanh ly": "thanh lý",
    "pass": "thanh lý",
    "sm": "showroom",
    "pky": "phụ kiện",
    "đt": "đổi trả",
    "sp": "sản phẩm",
    "kh": "khách hàng",
    "cskh": "chăm sóc khách hàng",
    "mem": "thành viên",
    "nv": "nhân viên"
}

# 2. Only policy questions may use the knowledge index.
INTENT_TO_TOPIC_MAP: Dict[str, Optional[str]] = {
    IntentEnum.OVERVIEW.value: None,
    IntentEnum.PRODUCT.value: None,
    IntentEnum.BOOKING.value: None,
    IntentEnum.SUPPORT.value: None,
    IntentEnum.FALLBACK.value: None,
}


POLICY_SUB_INTENTS = frozenset({
    "deposit_policy", "deposit_refund", "rental_pricing",
    "receive_and_return", "brand_import_policy", "membership_info",
})


def is_policy_question(message: str, sub_intent: Optional[str] = None) -> bool:
    """Decide whether the policy knowledge index is relevant to a chat turn."""
    if sub_intent in POLICY_SUB_INTENTS:
        return True
    if sub_intent in {"product_overview", "product_price", "product_search", "product_size", "product_price_size", "product_rental_duration"}:
        return False
    from app.services.knowledge_media_policy import is_knowledge_image_request

    if is_knowledge_image_request(message):
        return True
    text = (message or "").casefold()
    return any(term in text for term in (
        "chính sách", "quy định", "quy chế", "điều khoản", "đặt cọc",
        "hoàn cọc", "tiền cọc", "đổi trả", "bồi thường", "phí trễ",
        "thời gian thuê", "giao nhận", "giặt ủi", "gói thành viên",
        "quyền lợi gói", "membership",
    ))
