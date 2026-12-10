from pydantic import BaseModel, Field, HttpUrl, ConfigDict
from typing import Literal, Optional, List, Dict, Any
from datetime import datetime

class DocumentMetadata(BaseModel):
    # Định danh & Quản trị tài liệu
    record_id: Optional[str] = Field(default=None, description="Mã bản ghi nghiệp vụ (VD: DOC-CHINH-SACH-01)")
    document_title: Optional[str] = Field(default=None, description="Tiêu đề tài liệu đầy đủ")
    topic: str = Field(..., description="Chủ đề chính (VD: chinh_sach, hoi_vien, quy_trinh)")
    sub_topic: Optional[str] = Field(default=None, description="Chủ đề con (VD: hang_nhap_moi)")
    target_audience: Optional[str] = Field(default=None, description="Đối tượng áp dụng (VD: Khách thuê hàng mới)")
    status: Literal["active", "inactive"] = Field(default="active", description="Trạng thái hiệu lực của bài viết")
    version: str = Field(default="1.0", description="Phiên bản tài liệu")
    effective_date: Optional[str] = Field(default=None, description="Ngày có hiệu lực (YYYY-MM-DD)")
    updated_at: str = Field(..., description="Ngày cập nhật (định dạng YYYY-MM-DD)")
    approver: str = Field(..., description="Người phê duyệt nội dung (VD: Rentzy Business Team)")
    source_url: str = Field(..., description="URL nguồn chính thức của bài viết")

    # Phân cấp nội dung & Bối cảnh
    section_title: Optional[str] = Field(default=None, description="Tên tiểu mục trực tiếp")
    parent_section: Optional[str] = Field(default=None, description="Tên mục cha")
    heading_level: Optional[int] = Field(default=None, description="Cấp độ phân cấp (1, 2, 3...)")
    breadcrumb: Optional[str] = Field(default=None, description="Đường dẫn phân cấp đầy đủ [Tài liệu > Mục 1 > Mục 1.1]")

    # Phân loại nội dung & Từ khóa
    content_type: Optional[str] = Field(default="policy_rule", description="Loại nội dung: summary, policy_rule, faq, table, contact")
    key_terms: Optional[List[str]] = Field(default=None, description="Danh sách từ khóa quan trọng / số liệu then chốt")

    # Các trường tương thích cũ (Q&A legacy)
    question: Optional[str] = Field(default=None, description="Câu hỏi mẫu của người dùng (nếu có)")
    answer: Optional[str] = Field(default=None, description="Câu trả lời chính thức (nếu có)")

class DocumentBase(BaseModel):
    title: str = Field(..., description="Tiêu đề tài liệu sạch (không chứa mã ID thừa)")
    content: str = Field(..., description="Nội dung bài viết dùng cho Vector Search & RAG")
    metadata: DocumentMetadata

class DocumentCreate(DocumentBase):
    pass

class DocumentUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    status: Optional[Literal["active", "inactive"]] = None
    topic: Optional[str] = None
    sub_topic: Optional[str] = None
    record_id: Optional[str] = None
    question: Optional[str] = None
    answer: Optional[str] = None
    source_url: Optional[str] = None
    updated_at: Optional[str] = None
    approver: Optional[str] = None
    version: Optional[str] = None
    breadcrumb: Optional[str] = None
    content_type: Optional[str] = None

class DocumentResponse(BaseModel):
    id: str
    title: str
    metadata: DocumentMetadata
    created_at: datetime
    updated_at_dt: datetime

    model_config = ConfigDict(from_attributes=True)

class ChunkMetadata(DocumentMetadata):
    document_id: str
    chunk_id: Optional[str] = Field(default=None, description="Mã định danh duy nhất của chunk (VD: chk_45eeed6c_003)")
    chunk_index: int
    total_chunks: Optional[int] = Field(default=None, description="Tổng số chunks của tài liệu")
    prev_chunk_id: Optional[str] = Field(default=None, description="ID của chunk liền trước")
    next_chunk_id: Optional[str] = Field(default=None, description="ID của chunk liền sau")


class ImageChunkPreview(BaseModel):
    chunk_index: int
    section_title: Optional[str] = None
    breadcrumb: Optional[str] = None
    content_type: str = "policy_rule"
    key_terms: List[str] = Field(default_factory=list)
    clean_content: str
    char_count: int


class ImageExtractPreviewResponse(BaseModel):
    filename: str
    layout_type: Literal["policy_poster", "comparison_grid", "step_flow", "faq_list", "general"] = "general"
    warnings: List[str] = Field(default_factory=list)
    document: DocumentCreate
    preview_chunks: List[ImageChunkPreview] = Field(default_factory=list)
    total_chunks: int = 0

class SearchFilter(BaseModel):
    status: Optional[Literal["active", "inactive"]] = Field(default="active", description="Mặc định chỉ tìm bài active")
    record_id: Optional[str] = Field(default=None, description="Lọc chính xác theo Mã nghiệp vụ")
    document_id: Optional[str] = Field(default=None, description="Lọc theo ID tài liệu gốc")
    topic: Optional[str] = Field(default=None, description="Lọc theo chủ đề")
    sub_topic: Optional[str] = Field(default=None, description="Lọc theo chủ đề con")
    content_type: Optional[str] = Field(default=None, description="Lọc theo loại nội dung: summary, policy_rule, faq, table")
    approver: Optional[str] = Field(default=None, description="Lọc theo người phê duyệt")
    version: Optional[str] = Field(default=None, description="Lọc theo phiên bản")
    source_url: Optional[str] = Field(default=None, description="Lọc theo URL nguồn")

class SearchRequest(BaseModel):
    query: str = Field(..., description="Câu hỏi hoặc từ khóa tìm kiếm")
    top_k: int = Field(default=5, ge=1, le=50, description="Số lượng chunk trả về")
    filter: Optional[SearchFilter] = Field(default_factory=SearchFilter, description="Bộ lọc đa metadata")

class SearchResultItem(BaseModel):
    chunk_id: str
    question: Optional[str] = Field(default=None, description="Câu hỏi trích xuất riêng")
    answer: Optional[str] = Field(default=None, description="Câu trả lời trích xuất riêng")
    content: str = Field(..., description="Nội dung đầy đủ dùng làm Context cho LLM")
    score: float
    metadata: ChunkMetadata

class SearchResponse(BaseModel):
    query: str
    total_results: int
    results: List[SearchResultItem]

class BatchDeleteRequest(BaseModel):
    document_ids: List[str] = Field(..., min_length=1, description="Danh sách ID các tài liệu cần xóa")

class BatchDeleteResponse(BaseModel):
    message: str
    deleted_count: int
    deleted_ids: List[str]
    cleanup_status: Literal["completed", "pending"]
