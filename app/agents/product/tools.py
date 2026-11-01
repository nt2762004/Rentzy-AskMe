"""
Tools for Product Agent — Tìm kiếm sản phẩm trong kho trang phục Rentzy.
"""

import logging
from typing import Any, Dict, List, Optional

from app.services.embedder import embedding_service
from app.services.product_search import visual_product_search_service

logger = logging.getLogger(__name__)

# Bộ đệm lưu trữ danh sách sản phẩm gần nhất mà tool tìm thấy
_last_tool_products: List[Dict[str, Any]] = []


def get_last_tool_products() -> List[Dict[str, Any]]:
    """Lấy danh sách sản phẩm gần nhất mà tool vừa tìm thấy."""
    global _last_tool_products
    return list(_last_tool_products)


def clear_last_tool_products():
    """Xóa bộ đệm sản phẩm của tool."""
    global _last_tool_products
    _last_tool_products = []


def search_rentzy_catalog(
    query: str,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    size: Optional[str] = None,
    color: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 4,
) -> str:
    """Tìm kiếm các mẫu trang phục thực tế đang sẵn sàng cho thuê trong kho sản phẩm Rentzy.
    Sử dụng công cụ này khi khách hàng hỏi tìm mẫu váy, đầm dạ hội, trang phục đi tiệc,
    hỏi giá thuê của một sản phẩm, hoặc cần gợi ý trang phục theo màu sắc, kích cỡ, ngân sách.

    Args:
        query: Mô tả hoặc tên trang phục khách đang tìm (ví dụ: "đầm ngắn ren hoa kem", "váy maxi hở lưng hồng", "đầm dạ hội xanh").
        min_price: Ngân sách thuê tối thiểu tính bằng VNĐ (ví dụ: 300000 hoặc 500000). Bỏ trống nếu không có chặn dưới.
        max_price: Ngân sách thuê tối đa tính bằng VNĐ (ví dụ: 500000 hoặc 800000). Bỏ trống nếu khách không giới hạn giá tối đa.
        size: Kích cỡ trang phục mong muốn (ví dụ: "S", "M", "L", "F"). Bỏ trống nếu không yêu cầu size.
        color: Màu sắc chủ đạo (ví dụ: "hồng", "trắng", "kem", "đen", "xanh", "đỏ"). Bỏ trống nếu không yêu cầu màu.
        category: Phân loại trang phục: "dress" (đầm/váy), "evening_dress" (đầm dạ hội), "skirt" (chân váy), "top" (áo), "pants" (quần). Bỏ trống nếu không rõ.
        limit: Số lượng sản phẩm tối đa cần lấy (mặc định 4).
    """
    global _last_tool_products
    logger.info(
        "  └── [ProductAgent:Tool] Kích hoạt search_rentzy_catalog(query='%s', min_price=%s, max_price=%s, size=%s, color=%s, category=%s, limit=%d)",
        query,
        min_price,
        max_price,
        size,
        color,
        category,
        limit,
    )

    try:
        query_vector = embedding_service.generate_embedding(query)
        products = visual_product_search_service.search_by_vector(
            query_vector=query_vector,
            top_k=limit,
            min_price=min_price,
            max_price=max_price,
            size=size,
            category=category,
            color=color,
        )

        _last_tool_products = products

        if not products:
            return "Hiện tại trong tủ đồ Rentzy chưa có mẫu trang phục nào khớp với tiêu chí tìm kiếm này."

        formatted_lines = [
            f"Đã tìm thấy {len(products)} mẫu trang phục phù hợp trong tủ đồ Rentzy:"
        ]
        for idx, p in enumerate(products, 1):
            price_str = f"{p['rental_price']:,}đ".replace(",", ".")
            sizes_str = ", ".join(p.get("available_sizes") or []) or "Freesize"
            formatted_lines.append(
                f"{idx}. {p['name']} (Mã SKU: {p['product_id']})\n"
                f"   - Giá thuê: {price_str} / gói 3 ngày\n"
                f"   - Size có sẵn: {sizes_str}\n"
                f"   - Màu sắc: {p.get('color') or 'Tiêu chuẩn'} | Phân loại: {p.get('category')}\n"
                f"   - Mô tả thiết kế: {p.get('description') or 'Thiết kế cao cấp tại Rentzy'}"
            )

        return "\n".join(formatted_lines)

    except Exception as exc:
        logger.error("  └── [ProductAgent:Tool:Error] Lỗi khi tìm kiếm catalog: %s", exc)
        return "Tạm thời không thể kết nối tới cơ sở dữ liệu tủ đồ Rentzy."
