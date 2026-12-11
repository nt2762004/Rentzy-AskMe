import re
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Literal, Optional, List, Dict, Any
from datetime import datetime

from app.core.pii import normalize_vietnam_phone
from app.core.actions import PendingAction
from app.schemas.product import VisualResultType

class ChatMessage(BaseModel):
    role: str = Field(..., description="Vai trò: 'user', 'assistant', 'system'")
    content: str = Field(..., description="Nội dung tin nhắn")
    segments: Optional[List[str]] = Field(default=None, description="Các đoạn phản hồi đã ngắt nhịp khi hiển thị")
    image_url: Optional[str] = Field(default=None, description="Đường dẫn ảnh nếu tin nhắn có đính kèm ảnh")
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat(), description="Thời gian gửi tin nhắn")

class UserProfile(BaseModel):
    name: Optional[str] = Field(default=None, description="Họ và tên khách hàng")
    phone: Optional[str] = Field(default=None, description="Số điện thoại liên hệ")
    email: Optional[str] = Field(default=None, description="Email (tùy chọn)")


class ChatRequest(BaseModel):
    session_id: str = Field(..., description="Mã định danh phiên làm việc (Session UUID)")
    message: Optional[str] = Field(default=None, description="Tin nhắn/câu hỏi tự nhiên của người dùng")
    client_action: Optional[Literal[
        "show_visual_search_guidance",
        "get_support_hotline",
        "get_showroom_address",
    ]] = Field(default=None, description="Thao tác UI rõ nghĩa, không cần LLM phân loại")
    burst_messages: Optional[List[str]] = Field(
        default=None,
        max_length=6,
        description="Danh sách nguyên văn từng tin nhắn con khi khách gửi nhiều tin liên tiếp trong một lượt",
    )
    user_profile: Optional[UserProfile] = Field(default=None, description="Thông tin khách hàng cung cấp (nếu có)")

    @model_validator(mode="after")
    def validate_single_input(self):
        if self.burst_messages is not None:
            cleaned = [str(item).strip() for item in self.burst_messages if str(item or "").strip()]
            self.burst_messages = cleaned or None
        if not (self.message or "").strip() and self.burst_messages:
            self.message = "\n".join(self.burst_messages)
        has_message = bool((self.message or "").strip())
        has_action = bool(self.client_action)
        if has_message == has_action:
            raise ValueError("Cần cung cấp đúng một trong message hoặc client_action.")
        if has_action and self.burst_messages:
            raise ValueError("client_action không đi kèm burst_messages.")
        if has_message:
            self.message = self.message.strip()
        return self


class ChatAction(BaseModel):
    type: Literal["upload_image", "call_support", "open_map", "open_zalo"] = Field(..., description="Loại thao tác UI được phép thực hiện")
    label: str = Field(default="📷 Gửi ảnh", description="Nhãn hiển thị trên nút thao tác")
    phone: Optional[str] = Field(default=None, description="Số hotline chính thức do backend cung cấp")
    display_phone: Optional[str] = Field(default=None, description="Số hotline đã định dạng để hiển thị")
    address: Optional[str] = Field(default=None, description="Địa chỉ showroom chính thức do backend cung cấp")
    url: Optional[str] = Field(default=None, description="Liên kết backend đã cho phép cho thao tác UI")


class ChatResponse(BaseModel):
    session_id: str = Field(..., description="Mã định danh phiên làm việc")
    intent: str = Field(..., description="Mã Intent nhận diện được (1 trong 14 mã)")
    intent_title: str = Field(..., description="Tên tiếng Việt hiển thị của Intent")
    confidence: float = Field(..., description="Độ tin cậy nhận diện Intent (0.00 -> 1.00)")
    reply_message: str = Field(..., min_length=1, description="Câu trả lời phản hồi cho khách hàng")
    reply_segments: Optional[List[str]] = Field(
        default=None,
        description="Các đoạn phản hồi ngắn đã ngắt ý tự nhiên để hiển thị từng nhịp",
    )
    reply_segment_attachments: Optional[List[List[str]]] = Field(
        default=None,
        description="Nhóm đính kèm (products, recommendation_products, knowledge_assets, actions) khớp với từng đoạn",
    )
    reply_error: Optional[str] = None
    visual_result_type: Optional[VisualResultType] = Field(
        default=None,
        description="Trạng thái kết quả tìm kiếm ảnh do backend xác định",
    )
    need_clarification: bool = Field(default=False, description="True nếu chatbot cần hỏi lại để làm rõ ý định")
    suggest_sales: bool = Field(default=False, description="True nếu đề xuất chuyển sang nhân viên Sales")
    suggested_options: Optional[List[str]] = Field(default=None, description="Danh sách gợi ý chọn lựa khi cần làm rõ nhu cầu")
    sources: Optional[List[Dict[str, Any]]] = Field(default=None, description="Trích dẫn các bài viết nguồn từ Story 1 nếu có")
    products: Optional[List[Dict[str, Any]]] = Field(default=None, description="Danh sách sản phẩm gợi ý nếu có")
    recommendation_products: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Danh sách sản phẩm tham khảo, không phải kết quả nhận diện",
    )
    actions: List[ChatAction] = Field(default_factory=list, description="Các thao tác UI có cấu trúc")
    handled_by: Optional[str] = Field(default=None, description="Tên Agent hoặc Sub-agent chịu trách nhiệm xử lý yêu cầu")
    require_contact_info: bool = Field(default=False, description="True nếu hành động yêu cầu khách phải cung cấp Tên/SĐT (Lazy Gate)")
    has_contact_info: bool = Field(default=False, description="True khi session đã được định danh đầy đủ")
    identity_updated: bool = Field(default=False, description="True khi request này vừa nâng cấp session khách")
    offer_contact: bool = Field(default=False, description="Backend mời khách để lại liên hệ sau khi xác nhận quan tâm mẫu từ ảnh")


class SessionState(BaseModel):
    session_id: str
    messages: List[ChatMessage] = Field(default_factory=list)
    fallback_count: int = 0
    current_intent: Optional[str] = None
    focused_product: Optional[Dict[str, Any]] = None
    product_contexts: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Toàn bộ nhóm sản phẩm đã hiển thị trong phiên 24 giờ",
    )
    visual_searches: List[Dict[str, Any]] = Field(default_factory=list)
    pending_visual_selection: List[str] = Field(default_factory=list)
    asked_products: List[Dict[str, Any]] = Field(default_factory=list)
    product_request_events: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Liên kết lượt hỏi của khách với các sản phẩm đã được backend xác định",
    )
    shown_knowledge_assets: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Các ảnh tài liệu tri thức đã gửi trong phiên để tránh gửi lặp lại ở các lượt sau",
    )
    last_product_fact_request: Optional[Dict[str, Any]] = None
    contact_invited: bool = False
    pending_consultation_offer: Optional[Dict[str, Any]] = None
    consultation_requested: bool = False
    user_profile: Optional[Dict[str, Any]] = None
    contact_capture: Dict[str, Any] = Field(
        default_factory=dict,
        description="Thông tin liên hệ từng phần và yêu cầu đang chờ trong luồng hội thoại",
    )
    profile_update: Dict[str, Any] = Field(
        default_factory=dict,
        description="Trạng thái cập nhật thông tin khách hàng do backend quản lý",
    )
    pending_action: Optional[PendingAction] = Field(
        default=None,
        description="Action backend đang chờ dữ liệu hoặc vừa hoàn tất trong session",
    )
    profile_revision: int = Field(default=0, description="Phiên bản dữ liệu khách hàng trong session")
    is_guest: bool = False
    has_contact_info: bool = False
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class ChatInitRequest(BaseModel):
    session_id: Optional[str] = Field(default=None, description="Session ID hiện tại nếu client đã lưu trước đó")
    name: Optional[str] = Field(default=None, description="Họ và tên khách hàng")
    phone: Optional[str] = Field(default=None, description="Số điện thoại liên hệ")
    email: Optional[str] = Field(default=None, description="Email (tùy chọn)")
    is_guest: bool = Field(default=False, description="True nếu khách bấm 'Bỏ qua để hỏi nhanh'")

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if len(v) < 2:
            raise ValueError("Họ và tên phải có ít nhất 2 ký tự.")
        return v

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not v.strip():
            return None
        normalized = normalize_vietnam_phone(v)
        if not normalized:
            raise ValueError("Số điện thoại không hợp lệ (cần đúng 10 số và bắt đầu bằng số 0).")
        return normalized

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", v):
            raise ValueError("Địa chỉ email không đúng định dạng.")
        return v


class ChatInitResponse(BaseModel):
    session_id: str
    session_token: str
    expires_in: int
    is_guest: bool
    has_contact_info: bool
    user_name: Optional[str] = None
    masked_phone: Optional[str] = None
    chat_history: List[ChatMessage] = Field(default_factory=list)
    restored_from_history: bool = False


class ChatHistoryResponse(BaseModel):
    session_id: str
    is_active: bool
    has_contact_info: bool
    user_profile: Optional[Dict[str, Any]] = None
    chat_history: List[ChatMessage] = Field(default_factory=list)
    contact_invited: bool = False


class ChatResetRequest(BaseModel):
    session_id: str


class ChatSessionResponse(BaseModel):
    session_id: str
    session_token: str
    expires_in: int


class ChatResetResponse(BaseModel):
    success: bool = True
    session_id: str
    session_token: str
    expires_in: int
    message: str = "Đã làm mới phiên hội thoại thành công."


class ChatContactRequest(BaseModel):
    session_id: str
    phone: str
    name: Optional[str] = None
    email: Optional[str] = None

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value: str) -> str:
        normalized = normalize_vietnam_phone(value)
        if not normalized:
            raise ValueError("Số điện thoại phải có 10 số và bắt đầu bằng 0.")
        return normalized

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: Optional[str]) -> Optional[str]:
        value = " ".join((value or "").split())
        if value and (len(value) < 2 or len(value) > 80):
            raise ValueError("Tên phải có từ 2 đến 80 ký tự.")
        return value or None

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        if value and (len(value) > 255 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value)):
            raise ValueError("Email không hợp lệ.")
        return value or None


class ChatContactResponse(BaseModel):
    accepted: bool = True
    masked_phone: str
    reply_message: str
    reply_error: Optional[str] = None

