"""
Tools for Product Agent — Tìm kiếm sản phẩm trong kho trang phục Rentzy.
"""

import logging
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from app.core.tools import ToolExecutionContext, ToolInput, ToolResult
from app.services.rentzy_brands import normalize_brand_key
from app.services.rentzy_catalog import rentzy_catalog_service
from app.core.pii import redact_pii_for_llm
from app.services.session import session_service

logger = logging.getLogger(__name__)


class CatalogSearchInput(ToolInput):
    query: str = Field(min_length=1, max_length=200)
    min_price: Optional[int] = Field(default=None, ge=0)
    max_price: Optional[int] = Field(default=None, ge=0)
    size: Optional[str] = Field(default=None, max_length=40)
    color: Optional[str] = Field(default=None, max_length=40)
    category: Optional[str] = Field(default=None, max_length=40)
    limit: int = Field(default=4, ge=1, le=4)

    @model_validator(mode="after")
    def validate_search(self):
        if self.min_price is not None and self.max_price is not None:
            if self.min_price > self.max_price:
                raise ValueError("min_price must not exceed max_price")
        if redact_pii_for_llm(self.query) != self.query:
            raise ValueError("query must not contain contact information")
        return self


class ProductDetailInput(ToolInput):
    product_id: str = Field(pattern=r"^[0-9]{1,20}$")


def _collect_grounded_product_ids(value: Any) -> set[str]:
    grounded: set[str] = set()
    if isinstance(value, dict):
        for key in ("product_id", "id"):
            candidate = value.get(key)
            if candidate is not None and str(candidate).isdigit():
                grounded.add(str(candidate))
        for nested in value.values():
            grounded.update(_collect_grounded_product_ids(nested))
    elif isinstance(value, (list, tuple)):
        for nested in value:
            grounded.update(_collect_grounded_product_ids(nested))
    return grounded


def handle_search_catalog(
    context: ToolExecutionContext,
    tool_input: CatalogSearchInput,
) -> ToolResult:
    """Return structured catalog data from Rentzy's authoritative API."""

    del context
    try:
        products = find_rentzy_products(**tool_input.model_dump(exclude_none=True))
    except Exception:
        return ToolResult(
            status="service_unavailable",
            response_code="TOOL_PROVIDER_UNAVAILABLE",
            provider="rentzy_catalog",
        )
    _last_tool_products.set(tuple(dict(item) for item in products))
    return ToolResult(
        status="success",
        response_code="CATALOG_SEARCH_COMPLETED" if products else "CATALOG_SEARCH_EMPTY",
        data={"products": products, "count": len(products)},
        provider="rentzy_catalog",
    )


def handle_get_product_detail(
    context: ToolExecutionContext,
    tool_input: ProductDetailInput,
) -> ToolResult:
    """Read a product only when its ID was previously grounded by the backend."""

    requested_id = str(tool_input.product_id)
    grounded_ids = set(context.grounded_product_ids)
    if requested_id not in grounded_ids:
        session = session_service.get_session(context.session_id)
        grounded_ids.update(_collect_grounded_product_ids(
            [
                getattr(session, "product_contexts", []),
                getattr(session, "visual_searches", []),
            ]
        ))
    if requested_id not in grounded_ids:
        return ToolResult(
            status="rejected",
            response_code="PRODUCT_ID_NOT_GROUNDED",
        )
    try:
        detail = rentzy_catalog_service.get_product_by_id(int(requested_id))
    except Exception:
        return ToolResult(
            status="service_unavailable",
            response_code="TOOL_PROVIDER_UNAVAILABLE",
            provider="rentzy_catalog",
        )
    if not detail or str(detail.get("product_id")) != requested_id:
        return ToolResult(
            status="failed",
            response_code="PRODUCT_DETAIL_NOT_FOUND",
        )
    return ToolResult(
        status="success",
        response_code="PRODUCT_DETAIL_FOUND",
        data={"product": detail},
        provider="rentzy_catalog",
    )

# Bộ đệm lưu trữ danh sách sản phẩm gần nhất mà tool tìm thấy
_last_tool_products: ContextVar[tuple[Dict[str, Any], ...]] = ContextVar(
    "last_tool_products",
    default=(),
)


def find_rentzy_products(
    query: str,
    *,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    size: Optional[str] = None,
    color: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 4,
) -> List[Dict[str, Any]]:
    """Search the live Rentzy API and apply conservative business filters."""
    candidates = rentzy_catalog_service.search_products(
        query,
        page=1,
        page_size=max(10, limit * 3),
        max_pages=3,
    )
    filtered: List[Dict[str, Any]] = []
    for product in candidates:
        price = int(product.get("rental_price") or 0)
        if min_price and price and price < min_price:
            continue
        if max_price and price and price > max_price:
            continue
        available_sizes = [str(value).upper() for value in (product.get("available_sizes") or [])]
        if size and available_sizes and size.upper() not in available_sizes:
            continue
        product_blob = normalize_brand_key(
            f"{product.get('name', '')} {product.get('category', '')} {product.get('color', '')}"
        )
        if color and normalize_brand_key(color) not in product_blob:
            continue
        if category and normalize_brand_key(category) not in product_blob:
            # Category vocabularies differ between the API and chatbot. Treat
            # this as a soft filter so valid API search results are not erased.
            pass
        filtered.append(product)
    return filtered[:limit]


def get_last_tool_products() -> List[Dict[str, Any]]:
    """Lấy danh sách sản phẩm gần nhất mà tool vừa tìm thấy."""
    return [dict(item) for item in _last_tool_products.get()]


def clear_last_tool_products():
    """Xóa bộ đệm sản phẩm của tool."""
    _last_tool_products.set(())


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
    if not isinstance(query, str) or not query.strip() or len(query) > 200:
        logger.warning("[ProductAgent:Tool] rejected=invalid_query")
        return "Nàng vui lòng mô tả ngắn gọn mẫu trang phục muốn tìm ạ."
    if redact_pii_for_llm(query) != query:
        logger.warning("[ProductAgent:Tool] rejected=pii_in_query")
        return "Nàng vui lòng mô tả trang phục mà không kèm thông tin liên hệ ạ."
    try:
        limit = max(1, min(4, int(limit)))
        min_price = int(min_price) if min_price is not None else None
        max_price = int(max_price) if max_price is not None else None
    except (TypeError, ValueError, OverflowError):
        logger.warning("[ProductAgent:Tool] rejected=invalid_numeric_filter")
        return "Nàng vui lòng cho mình biết lại khoảng giá muốn tìm ạ."
    if (min_price is not None and min_price < 0) or (max_price is not None and max_price < 0) or (
        min_price is not None and max_price is not None and min_price > max_price
    ):
        logger.warning("[ProductAgent:Tool] rejected=invalid_price_range")
        return "Khoảng giá Nàng chọn chưa hợp lệ, Nàng cho mình biết lại giúp mình ạ."
    for value in (size, color, category):
        if value is not None and (not isinstance(value, str) or len(value) > 40):
            logger.warning("[ProductAgent:Tool] rejected=invalid_text_filter")
            return "Tiêu chí tìm kiếm chưa hợp lệ, Nàng cho mình biết lại giúp mình ạ."
    logger.info("[ProductAgent:Tool] search query_length=%d limit=%d", len(query), limit)

    try:
        products = find_rentzy_products(
            query,
            min_price=min_price,
            max_price=max_price,
            size=size,
            category=category,
            color=color,
            limit=limit,
        )

        _last_tool_products.set(tuple(dict(item) for item in products))

        if not products:
            return "Hiện tại trong tủ đồ Rentzy chưa có mẫu trang phục nào khớp với tiêu chí tìm kiếm này."

        formatted_lines = [
            f"Đã tìm thấy {len(products)} mẫu trang phục phù hợp trong tủ đồ Rentzy:"
        ]
        for idx, p in enumerate(products, 1):
            price_str = f"{p['rental_price']:,}đ".replace(",", ".")
            sizes_str = ", ".join(p.get("available_sizes") or []) or "Chưa có thông tin size"
            formatted_lines.append(
                f"{idx}. {p['name']} (Mã SKU: {p['product_id']})\n"
                f"   - Giá thuê: {price_str}\n"
                f"   - Size được liệt kê: {sizes_str}\n"
                f"   - Màu sắc: {p.get('color') or 'Tiêu chuẩn'} | Phân loại: {p.get('category')}\n"
            )

        return "\n".join(formatted_lines)

    except Exception as exc:
        logger.error("[ProductAgent:Tool] catalog_error type=%s", type(exc).__name__)
        return "Tạm thời không thể kết nối tới cơ sở dữ liệu tủ đồ Rentzy."
