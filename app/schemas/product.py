from pydantic import BaseModel, Field, model_validator
from typing import Any, Dict, Literal, Optional, List


VisualResultType = Literal[
    "exact_match",
    "similar_match",
    "no_confident_match",
]


class ProductCard(BaseModel):
    product_id: str = Field(..., description="Mã sản phẩm SKU của Rentzy")
    name: str = Field(..., description="Tên trang phục")
    category: str = Field(..., description="Phân loại (dress, evening_dress, skirt, top, pants)")
    color: Optional[str] = Field(default=None, description="Màu sắc chính")
    rental_price: int = Field(..., description="Giá thuê niêm yết (VNĐ)")
    brand_price: Optional[int] = Field(default=None, description="Giá mua mới thương hiệu")
    available_sizes: List[str] = Field(default_factory=list, description="Danh sách size có sẵn (S, M, L, F)")
    primary_image_url: Optional[str] = Field(default=None, description="Đường dẫn ảnh đại diện sản phẩm")
    product_detail_url: Optional[str] = Field(default=None, description="Link xem chi tiết sản phẩm trên website Rentzy")
    status: str = Field(default="active", description="Trạng thái sản phẩm (active)")
    description: Optional[str] = Field(default="", description="Mô tả kiểu dáng, chất liệu")
    similarity_score: float = Field(..., description="Độ tương đồng thị giác Cosine (0.00 -> 1.00)")
    rerank_reason: Optional[str] = Field(default=None, description="Lý do đánh giá tương đồng của Stylist AI")
    brand_name: Optional[str] = Field(default=None, description="Tên thương hiệu đã được Rentzy xác minh")
    match_type: Optional[Literal[
        "exact",
        "same_design_variant",
        "catalog_visual_match",
    ]] = Field(
        default=None,
        description="Mức khớp do backend xác định: exact, same_design_variant hoặc catalog_visual_match",
    )
    is_coming: Optional[bool] = Field(
        default=None,
        description="True nếu là hàng sắp về (isComing=true), False nếu có sẵn, None nếu chưa xác minh",
    )
    availability_status: Optional[Literal["available", "coming_soon"]] = Field(
        default=None,
        description="Trạng thái hàng do backend xác định: available (có sẵn) hoặc coming_soon (hàng sắp về)",
    )


class RecommendationProductCard(ProductCard):
    recommendation_reason: str = Field(
        default="Thiết kế tham khảo từ catalog Rentzy",
        description="Lý do backend đưa sản phẩm vào nhóm tham khảo",
    )


class VisualSearchResponse(BaseModel):
    session_id: str = Field(..., description="ID phiên hội thoại")
    intent: str = Field(default="product_search", description="Mã Intent")
    intent_title: str = Field(default="Tìm kiếm Trang phục bằng Hình ảnh", description="Tên Intent")
    reply_message: str = Field(..., description="Lời thoại tư vấn của AI")
    reply_segments: Optional[List[str]] = Field(
        default=None,
        description="Các đoạn phản hồi ngắn đã ngắt ý tự nhiên để hiển thị từng nhịp",
    )
    reply_segment_attachments: Optional[List[List[str]]] = Field(
        default=None,
        description="Nhóm đính kèm khớp với từng đoạn phản hồi",
    )
    reply_error: Optional[str] = None
    visual_search_issue: Optional[Literal[
        "verification_unavailable", "retrieval_unavailable", "processing_unavailable",
    ]] = None
    visual_result_type: Optional[VisualResultType] = Field(
        default=None,
        description="Trạng thái kết quả catalog; null khi dịch vụ thị giác không khả dụng",
    )
    total_found: int = Field(default=0, description="Tổng số sản phẩm tìm thấy")
    products: List[ProductCard] = Field(default_factory=list, description="Danh sách thẻ sản phẩm gợi ý")
    recommendation_products: List[RecommendationProductCard] = Field(
        default_factory=list,
        description="Sản phẩm tham khảo, tách biệt với kết quả nhận diện",
    )
    suggested_options: Optional[List[str]] = Field(default=None, description="Gợi ý thao tác nhanh tiếp theo")
    image_url: Optional[str] = Field(default=None, description="Đường dẫn ảnh người dùng đã gửi và lưu trữ")
    handled_by: str = Field(default="catalog_visual_agent", description="Agent xử lý")
    offer_contact: bool = False
    actions: List[Dict[str, Any]] = Field(default_factory=list)
    require_contact_info: bool = False
    has_contact_info: bool = False

    @model_validator(mode="after")
    def validate_result_groups(self):
        if self.visual_result_type == "no_confident_match" and self.products:
            raise ValueError(
                "no_confident_match cannot contain identified product cards"
            )
        return self
