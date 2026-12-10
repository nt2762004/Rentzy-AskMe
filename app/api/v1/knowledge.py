from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status, Query, UploadFile, File, Form
from pydantic import ValidationError
from sqlalchemy.orm import Session, selectinload
from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from app.core.config import settings
from app.db.postgres import get_db
from app.models.document import Document, DocumentAsset, DocumentChunk
from app.schemas.knowledge import (
    DocumentCreate, DocumentUpdate, DocumentResponse, DocumentMetadata,
    SearchRequest, SearchResponse, BatchDeleteRequest, BatchDeleteResponse,
    ImageChunkPreview, ImageExtractPreviewResponse,
)
from app.services.extractor import excel_extractor
from app.services.docx_extractor import docx_extractor
from app.services.image_extractor import (
    ALLOWED_IMAGE_EXTENSIONS,
    ImageExtractResult,
    ImageExtractionError,
    StoredImagePayload,
    image_extractor,
    optimize_image_for_storage,
)
from app.services.ingestion import ingestion_service
from app.services.chunker import infer_stored_chunk_metadata, text_chunker
from app.services.embedding_errors import EmbeddingQuotaExhausted
from app.services.search import search_service
from app.core.auth import verify_admin_access

router = APIRouter(
    prefix="/knowledge",
    tags=["Knowledge Base"],
    dependencies=[Depends(verify_admin_access)],
)
public_router = APIRouter(
    prefix="/knowledge",
    tags=["Knowledge Base Assets"],
)
logger = logging.getLogger(__name__)


@router.post("/upload-docx", summary="Tải lên và nạp tự động file Word (.docx) vào Knowledge Base")
def upload_docx_document(
    file: UploadFile = File(..., description="File Word .docx của Rentzy"),
    topic: Optional[str] = Form(None, description="Chủ đề chính (tùy chọn ghi đè, VD: Chính sách, Gói thành viên)"),
    approver: Optional[str] = Form(None, description="Người phê duyệt (tùy chọn, mặc định: Rentzy Business Team)"),
    db: Session = Depends(get_db),
):
    """
    Tiếp nhận file .docx, tự động bóc tách:
    - Tiêu đề, phân cấp Heading (H1, H2, H3), nội dung Bảng biểu (Markdown Table).
    - Các ô chọn Dropdown / Selection Control (<w:sdt>).
    - Tự động phân đoạn theo cấu trúc phân cấp (Hierarchical Chunking) kèm Breadcrumb Context.
    - Lưu trữ Metadata vào PostgreSQL và Vector Embedding vào Qdrant Collection.
    """
    if not file.filename.lower().endswith(".docx"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Định dạng tệp không hợp lệ. Hệ thống chỉ hỗ trợ tệp Microsoft Word (.docx).",
        )

    try:
        raw_bytes = file.file.read()
        if len(raw_bytes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tệp rỗng (0 bytes). Vui lòng chọn tệp Word hợp lệ.",
            )

        # 1. Trích xuất tài liệu có cấu trúc từ file .docx
        doc_create = docx_extractor.extract_from_file(raw_bytes, filename=file.filename)

        # 2. Ghi đè metadata nếu người dùng có cung cấp qua Form
        if topic:
            doc_create.metadata.topic = topic
        if approver:
            doc_create.metadata.approver = approver

        # 3. Nạp vào PostgreSQL và Qdrant qua Ingestion Service
        db_doc = ingestion_service.ingest_document(db, doc_create)

        return {
            "message": "Nạp tài liệu Word (.docx) thành công!",
            "document_id": db_doc.id,
            "title": db_doc.title,
            "topic": db_doc.topic,
            "sub_topic": db_doc.sub_topic,
            "record_id": db_doc.record_id,
            "version": db_doc.version,
            "updated_at": db_doc.updated_at,
            "status": db_doc.status,
            "total_chunks": len(db_doc.chunks) if hasattr(db_doc, "chunks") and db_doc.chunks else 0,
        }

    except EmbeddingQuotaExhausted as exc:
        db.rollback()
        resume_after = (
            datetime.now(timezone.utc) + timedelta(seconds=exc.retry_after_seconds)
            if exc.retry_after_seconds is not None
            else None
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "reason": "embedding_quota_exhausted",
                "quota_scope": exc.quota_scope,
                "resume_after": resume_after.isoformat() if resume_after else None,
            },
        ) from exc
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xử lý nạp file Word (.docx): {str(exc)}",
        )


@router.post("/upload-docx-batch", summary="Tải lên và nạp hàng loạt file Word (.docx) vào Knowledge Base")
def upload_docx_batch(
    files: List[UploadFile] = File(..., description="Danh sách các file Word .docx của Rentzy"),
    topic: Optional[str] = Form(None, description="Chủ đề chính (áp dụng chung nếu điền, để trống sẽ tự động nhận diện từ từng file)"),
    approver: Optional[str] = Form(None, description="Người phê duyệt (tùy chọn, mặc định: Rentzy Business Team)"),
    db: Session = Depends(get_db),
):
    """
    Tiếp nhận nhiều file .docx cùng một lúc:
    - Lần lượt bóc tách cấu trúc từng file.
    - Nếu để trống topic, tự động nhận diện chủ đề riêng theo từng file.
    - Phân đoạn và đồng bộ vector lên Qdrant cho từng file.
    - Báo cáo chi tiết số lượng thành công, thất bại và lỗi cụ thể.
    """
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng chọn ít nhất một file Word (.docx) để tải lên.",
        )

    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    pending: List[Dict[str, Any]] = []
    stopped_reason: Optional[str] = None
    resume_after: Optional[str] = None

    for file_index, file in enumerate(files):
        filename = file.filename or "unknown.docx"
        if not filename.lower().endswith(".docx"):
            errors.append({
                "filename": filename,
                "error": "Định dạng không hợp lệ. Chỉ hỗ trợ file .docx",
            })
            continue

        try:
            raw_bytes = file.file.read()
            if len(raw_bytes) == 0:
                errors.append({
                    "filename": filename,
                    "error": "Tệp rỗng (0 bytes)",
                })
                continue

            doc_create = docx_extractor.extract_from_file(raw_bytes, filename=filename)

            if topic:
                doc_create.metadata.topic = topic
            if approver:
                doc_create.metadata.approver = approver

            db_doc = ingestion_service.ingest_document(db, doc_create)

            results.append({
                "filename": filename,
                "document_id": db_doc.id,
                "title": db_doc.title,
                "topic": db_doc.topic,
                "sub_topic": db_doc.sub_topic,
                "record_id": db_doc.record_id,
                "status": db_doc.status,
                "total_chunks": len(db_doc.chunks) if hasattr(db_doc, "chunks") and db_doc.chunks else 0,
            })
        except EmbeddingQuotaExhausted as exc:
            db.rollback()
            stopped_reason = "embedding_quota_exhausted"
            retry_at = (
                datetime.now(timezone.utc) + timedelta(seconds=exc.retry_after_seconds)
                if exc.retry_after_seconds is not None
                else None
            )
            resume_after = retry_at.isoformat() if retry_at else None
            pending.extend(
                {
                    "filename": pending_file.filename or "unknown.docx",
                    "reason": stopped_reason,
                }
                for pending_file in files[file_index:]
            )
            break
        except Exception as exc:
            db.rollback()
            errors.append({
                "filename": filename,
                "error": str(exc),
            })

    total_chunks_ingested = sum(r.get("total_chunks", 0) for r in results)

    return {
        "message": (
            f"Tạm dừng do hết quota embedding: {len(results)} thành công, "
            f"{len(pending)} chưa xử lý."
            if stopped_reason
            else f"Xử lý hoàn tất: {len(results)}/{len(files)} tài liệu thành công."
        ),
        "total_files": len(files),
        "successful_count": len(results),
        "failed_count": len(errors),
        "pending_count": len(pending),
        "stopped_reason": stopped_reason,
        "resume_after": resume_after,
        "total_chunks_ingested": total_chunks_ingested,
        "results": results,
        "errors": errors,
        "pending": pending,
    }


def _validate_and_read_image_upload(file: UploadFile) -> tuple[str, bytes]:
    filename = file.filename or "policy_image.png"
    ext = os.path.splitext(filename)[1].lower()
    content_type = (file.content_type or "").lower()
    allowed_mimes = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
    if ext not in ALLOWED_IMAGE_EXTENSIONS and content_type not in allowed_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Định dạng ảnh không hợp lệ. Hệ thống hỗ trợ PNG, JPG, JPEG hoặc WebP.",
        )

    raw_bytes = file.file.read()
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp ảnh rỗng (0 bytes). Vui lòng chọn ảnh hợp lệ.",
        )
    if len(raw_bytes) > 10 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dung lượng ảnh vượt quá giới hạn 10MB.",
        )
    return filename, raw_bytes


def _extract_image_from_upload(
    file: UploadFile,
    *,
    topic: Optional[str],
    approver: Optional[str],
    hints: Optional[str],
) -> tuple[ImageExtractResult, bytes, str]:
    filename, raw_bytes = _validate_and_read_image_upload(file)
    try:
        extracted = image_extractor.extract_from_bytes(
            raw_bytes,
            filename=filename,
            topic_override=topic,
            approver_override=approver,
            hints=hints,
        )
        return extracted, raw_bytes, filename
    except ImageExtractionError as exc:
        if exc.code == "invalid_image":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if exc.code == "invalid_model_output":
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post(
    "/extract-image",
    summary="Trích xuất ảnh chính sách sang Markdown phân cấp để xem trước và chỉnh sửa trước khi nạp",
    response_model=ImageExtractPreviewResponse,
)
def extract_image_preview(
    file: UploadFile = File(..., description="Ảnh chính sách/bảng ưu đãi (PNG, JPG, JPEG, WebP <= 10MB)"),
    topic: Optional[str] = Form(None, description="Chủ đề chính (tùy chọn ghi đè)"),
    approver: Optional[str] = Form(None, description="Người phê duyệt"),
    hints: Optional[str] = Form(None, description="Ghi chú hướng dẫn đọc ảnh (nếu có)"),
):
    """Đọc ảnh tài liệu bằng Gemini Vision và dựng danh sách chunk dự kiến mà chưa ghi database."""
    extracted, _, filename = _extract_image_from_upload(file, topic=topic, approver=approver, hints=hints)
    preview_raw = text_chunker.chunk_document(doc_id="preview-image", doc=extracted.document)
    preview_chunks = [
        ImageChunkPreview(
            chunk_index=chunk["chunk_index"],
            section_title=chunk["metadata"].section_title,
            breadcrumb=chunk["metadata"].breadcrumb,
            content_type=chunk["metadata"].content_type or "policy_rule",
            key_terms=chunk["metadata"].key_terms or [],
            clean_content=chunk.get("clean_content") or chunk["content"],
            char_count=len(chunk.get("clean_content") or chunk["content"]),
        )
        for chunk in preview_raw
    ]
    return ImageExtractPreviewResponse(
        filename=filename,
        layout_type=extracted.layout_type,
        warnings=extracted.warnings,
        document=extracted.document,
        preview_chunks=preview_chunks,
        total_chunks=len(preview_chunks),
    )


@router.post("/upload-image", summary="Trích xuất ảnh và nạp trực tiếp vào Knowledge Base")
def upload_image_document(
    file: UploadFile = File(..., description="Ảnh chính sách/bảng ưu đãi (PNG, JPG, JPEG, WebP <= 10MB)"),
    topic: Optional[str] = Form(None, description="Chủ đề chính (tùy chọn ghi đè)"),
    approver: Optional[str] = Form(None, description="Người phê duyệt"),
    hints: Optional[str] = Form(None, description="Ghi chú hướng dẫn đọc ảnh (nếu có)"),
    db: Session = Depends(get_db),
):
    """Đọc ảnh bằng Gemini Vision, lưu ảnh đã tối ưu vào DB, cắt chunk và đồng bộ Qdrant."""
    try:
        extracted, raw_bytes, filename = _extract_image_from_upload(
            file, topic=topic, approver=approver, hints=hints
        )
        stored_asset = optimize_image_for_storage(raw_bytes, filename=filename)
        db_doc = ingestion_service.ingest_document(db, extracted.document, assets=[stored_asset])
        asset_map = ingestion_service.list_asset_metadata_by_document_ids(db, [db_doc.id])
        return {
            "message": "Nạp tài liệu từ ảnh thành công!",
            "document_id": db_doc.id,
            "title": db_doc.title,
            "topic": db_doc.topic,
            "sub_topic": db_doc.sub_topic,
            "record_id": db_doc.record_id,
            "version": db_doc.version,
            "updated_at": db_doc.updated_at,
            "status": db_doc.status,
            "layout_type": extracted.layout_type,
            "warnings": extracted.warnings,
            "total_chunks": len(db_doc.chunks) if hasattr(db_doc, "chunks") and db_doc.chunks else 0,
            "assets": asset_map.get(db_doc.id, []),
        }
    except EmbeddingQuotaExhausted as exc:
        db.rollback()
        resume_after = (
            datetime.now(timezone.utc) + timedelta(seconds=exc.retry_after_seconds)
            if exc.retry_after_seconds is not None
            else None
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "reason": "embedding_quota_exhausted",
                "quota_scope": exc.quota_scope,
                "resume_after": resume_after.isoformat() if resume_after else None,
            },
        ) from exc
    except HTTPException:
        db.rollback()
        raise
    except ImageExtractionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xử lý nạp ảnh tài liệu: {str(exc)}",
        )


@router.post("/ingest-with-assets", summary="Nạp tài liệu đã chỉnh sửa kèm ảnh nguồn vào PostgreSQL và Qdrant")
def ingest_document_with_assets(
    document_json: str = Form(..., description="JSON của DocumentCreate đã duyệt/chỉnh sửa"),
    files: List[UploadFile] = File(default=[], description="Danh sách ảnh nguồn đi kèm (PNG, JPG, JPEG, WebP)"),
    db: Session = Depends(get_db),
):
    """Lưu tài liệu kèm ảnh tối ưu trong cùng transaction với chunk và vector."""
    try:
        doc_create = DocumentCreate.model_validate_json(document_json)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Dữ liệu tài liệu không hợp lệ: {exc.errors()}",
        ) from exc

    is_image_only = doc_create.metadata.content_type == "image_asset"
    if is_image_only and not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chế độ chỉ giữ ảnh (bỏ text) yêu cầu phải đính kèm ít nhất 1 ảnh.",
        )
    if not is_image_only and not (doc_create.content or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nội dung tài liệu không được để trống khi giữ text.",
        )

    stored_assets: List[StoredImagePayload] = []
    try:
        for upload in files or []:
            filename, raw_bytes = _validate_and_read_image_upload(upload)
            stored_assets.append(optimize_image_for_storage(raw_bytes, filename=filename))

        db_doc = ingestion_service.ingest_document(db, doc_create, assets=stored_assets)
        asset_map = ingestion_service.list_asset_metadata_by_document_ids(db, [db_doc.id])
        return {
            "id": db_doc.id,
            "document_id": db_doc.id,
            "title": db_doc.title,
            "total_chunks": len(db_doc.chunks) if hasattr(db_doc, "chunks") and db_doc.chunks else 0,
            "assets": asset_map.get(db_doc.id, []),
        }
    except EmbeddingQuotaExhausted as exc:
        db.rollback()
        resume_after = (
            datetime.now(timezone.utc) + timedelta(seconds=exc.retry_after_seconds)
            if exc.retry_after_seconds is not None
            else None
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "reason": "embedding_quota_exhausted",
                "quota_scope": exc.quota_scope,
                "resume_after": resume_after.isoformat() if resume_after else None,
            },
        ) from exc
    except HTTPException:
        db.rollback()
        raise
    except ImageExtractionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi lưu tài liệu kèm ảnh: {str(exc)}",
        )


@public_router.get("/assets/{asset_id}", summary="Tải ảnh tài liệu đang active")
def get_public_knowledge_asset(asset_id: str, db: Session = Depends(get_db)):
    """Phục vụ ảnh minh họa cho chatbot widget; chặn nếu tài liệu đã xóa hoặc inactive."""
    asset = (
        db.query(DocumentAsset)
        .join(Document, Document.id == DocumentAsset.document_id)
        .filter(DocumentAsset.id == asset_id, Document.status == "active")
        .first()
    )
    if not asset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy ảnh tài liệu")
    return Response(
        content=bytes(asset.data),
        media_type=asset.mime_type or "image/webp",
        headers={
            "Cache-Control": "public, max-age=3600",
            "ETag": f'"{asset.sha256}"',
        },
    )


@router.get("/documents/{doc_id}/assets/{asset_id}", summary="Xem ảnh đính kèm trong Admin (bao gồm inactive)")
def get_admin_document_asset(doc_id: str, asset_id: str, db: Session = Depends(get_db)):
    asset = (
        db.query(DocumentAsset)
        .filter(DocumentAsset.id == asset_id, DocumentAsset.document_id == doc_id)
        .first()
    )
    if not asset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy ảnh tài liệu")
    return Response(
        content=bytes(asset.data),
        media_type=asset.mime_type or "image/webp",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.post("/seed-excel", summary="Nạp toàn bộ dữ liệu từ file Excel Rentzy vào Postgres & Qdrant Cloud")
def seed_excel_data(db: Session = Depends(get_db)):
    """Đọc dữ liệu từ docs/Rentzy_AskMe_AI_Training_Data.xlsx và nạp tự động vào hệ thống."""
    try:
        documents = excel_extractor.extract_documents()
        ingested_docs = []
        for doc in documents:
            db_doc = ingestion_service.ingest_document(db, doc)
            ingested_docs.append({
                "id": db_doc.id,
                "record_id": db_doc.record_id,
                "title": db_doc.title,
                "topic": db_doc.topic,
                "sub_topic": db_doc.sub_topic,
                "question": db_doc.question,
                "answer": db_doc.answer
            })
        return {
            "message": "Nạp dữ liệu Excel thành công!",
            "total_ingested": len(ingested_docs),
            "documents": ingested_docs
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi nạp dữ liệu Excel: {str(e)}"
        )

@router.post("/ingest", summary="Nạp tài liệu mới thủ công", response_model=DocumentResponse)
def ingest_document(doc_create: DocumentCreate, db: Session = Depends(get_db)):
    """Nạp một bài viết/tài liệu mới kèm metadata đầy đủ."""
    db_doc = ingestion_service.ingest_document(db, doc_create)
    return DocumentResponse(
        id=db_doc.id,
        title=db_doc.title,
        metadata=DocumentMetadata(
            record_id=db_doc.record_id,
            sub_topic=db_doc.sub_topic,
            question=db_doc.question,
            answer=db_doc.answer,
            status=db_doc.status,
            topic=db_doc.topic,
            source_url=db_doc.source_url,
            updated_at=db_doc.updated_at,
            approver=db_doc.approver,
            version=db_doc.version
        ),
        created_at=db_doc.created_at,
        updated_at_dt=db_doc.updated_at_dt
    )

@router.post("/search", summary="Tìm kiếm ngữ nghĩa với bộ lọc Đa Metadata", response_model=SearchResponse)
def search_knowledge(search_req: SearchRequest):
    """
    Tìm kiếm thông tin trong Kho kiến thức.
    Bộ lọc mặc định chỉ trả về các chunk có status == 'active'.
    Có thể lọc kết hợp thêm: topic, sub_topic, record_id, approver, version, source_url.
    """
    return search_service.search_knowledge(search_req)

@router.get("/stats", summary="Thống kê tổng quan dữ liệu Knowledge Base")
def get_knowledge_stats(db: Session = Depends(get_db)):
    """Trả về số liệu thống kê giữa PostgreSQL và Qdrant Cloud."""
    return ingestion_service.get_collection_stats(db)


@router.post("/reconcile-qdrant", summary="Đồng bộ trạng thái và dọn vector thừa giữa PostgreSQL và Qdrant Cloud")
def reconcile_qdrant_with_db(
    dry_run: bool = Query(default=False, description="Chỉ kiểm tra chênh lệch, không ghi đè hoặc xóa trên Qdrant"),
    db: Session = Depends(get_db),
):
    """Đối chiếu toàn bộ vector trên Qdrant Cloud với bảng documents trong PostgreSQL."""
    return ingestion_service.reconcile_qdrant_with_db(db, dry_run=dry_run)


@router.put("/documents/{doc_id}/status", summary="Cập nhật trạng thái Active/Inactive của tài liệu")
def update_document_status(doc_id: str, new_status: str = Query(..., pattern="^(active|inactive)$"), db: Session = Depends(get_db)):
    """Cập nhật trạng thái tài liệu trong Postgres và đồng bộ tức thì trên Qdrant Cloud."""
    db_doc = ingestion_service.update_document_status(db, doc_id, new_status)
    if not db_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu")
    return {
        "message": f"Đã cập nhật trạng thái tài liệu sang '{new_status}'",
        "document_id": doc_id,
        "new_status": new_status
    }


@router.get("/documents", summary="Danh sách tài liệu trong PostgreSQL")
def list_documents(
    topic: Optional[str] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    db: Session = Depends(get_db)
):
    """Liệt kê danh sách tài liệu đang lưu trữ kèm số lượng chunk."""
    query = db.query(Document).options(selectinload(Document.chunks))
    if topic:
        query = query.filter(Document.topic == topic)
    if status_filter:
        query = query.filter(Document.status == status_filter)
    
    docs = query.order_by(Document.created_at.desc()).all()
    asset_map = ingestion_service.list_asset_metadata_by_document_ids(db, [d.id for d in docs])
    return [
        {
            "id": d.id,
            "title": d.title,
            "record_id": d.record_id,
            "topic": d.topic,
            "sub_topic": d.sub_topic,
            "question": d.question,
            "answer": d.answer,
            "source_url": d.source_url,
            "status": d.status,
            "version": d.version,
            "approver": d.approver,
            "updated_at": d.updated_at,
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "total_chunks": len(d.chunks) if d.chunks else 0,
            "total_assets": len(asset_map.get(d.id, [])),
        }
        for d in docs
    ]


@router.get("/documents/{doc_id}", summary="Xem chi tiết một tài liệu kèm danh sách Chunks")
def get_document_details(doc_id: str, db: Session = Depends(get_db)):
    """Trả về chi tiết một văn bản cùng toàn bộ Chunks đã được phân đoạn và metadata từ Qdrant."""
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu")
    
    chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).order_by(DocumentChunk.chunk_index.asc()).all()
    
    # Lấy thêm metadata phong phú từ Qdrant nếu có
    point_ids = [c.qdrant_point_id for c in chunks]
    payload_map: Dict[str, Any] = {}
    qdrant_available = True
    if point_ids:
        try:
            points_data = ingestion_service.client.retrieve(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                ids=point_ids,
                with_payload=True,
                with_vectors=False
            )
            for p in points_data:
                payload_map[str(p.id)] = p.payload or {}
        except Exception:
            qdrant_available = False
            logger.exception("[KnowledgeDetails:QdrantUnavailable] Document=%s", doc_id)

    if qdrant_available:
        missing_count = sum(point_id not in payload_map for point_id in point_ids)
        if missing_count:
            logger.warning(
                "[KnowledgeDetails:MissingPoints] Document=%s Missing=%d Total=%d Collection=%s",
                doc_id, missing_count, len(point_ids), settings.QDRANT_COLLECTION_NAME,
            )

    chunk_items = []
    for c in chunks:
        p_data = payload_map.get(c.qdrant_point_id, {})
        stored_metadata: Dict[str, Any] = {}
        if c.metadata_json:
            try:
                stored_metadata = json.loads(c.metadata_json)
                if not isinstance(stored_metadata, dict):
                    stored_metadata = {}
            except (TypeError, ValueError):
                logger.warning("[KnowledgeDetails:InvalidMetadata] Chunk=%s", c.id)
        inferred_metadata = infer_stored_chunk_metadata(c.content)

        def detail_value(field: str, default=None):
            for source in (stored_metadata, p_data, inferred_metadata):
                value = source.get(field)
                if value is not None and value != "":
                    return value
            return default

        chunk_items.append({
            "id": c.id,
            "chunk_index": c.chunk_index,
            "content": c.content,
            "qdrant_point_id": c.qdrant_point_id,
            "chunk_id": detail_value("chunk_id", f"chk_{doc.id[:8]}_{c.chunk_index:03d}"),
            "breadcrumb": detail_value("breadcrumb", f"[{doc.title}]"),
            "section_title": detail_value("section_title"),
            "parent_section": detail_value("parent_section"),
            "heading_level": detail_value("heading_level"),
            "content_type": detail_value("content_type", "unknown"),
            "key_terms": detail_value("key_terms", []),
            "target_audience": detail_value("target_audience"),
            "total_chunks": detail_value("total_chunks", len(chunks)),
            "prev_chunk_id": detail_value("prev_chunk_id"),
            "next_chunk_id": detail_value("next_chunk_id"),
            "qdrant_status": "unavailable" if not qdrant_available else (
                "present" if c.qdrant_point_id in payload_map else "missing"
            ),
        })

    doc_assets = ingestion_service.list_asset_metadata_by_document_ids(db, [doc.id]).get(doc.id, [])
    for item in doc_assets:
        item["admin_url"] = f"/api/v1/knowledge/documents/{doc.id}/assets/{item['id']}"

    return {
        "id": doc.id,
        "title": doc.title,
        "content": doc.content,
        "record_id": doc.record_id,
        "topic": doc.topic,
        "sub_topic": doc.sub_topic,
        "question": doc.question,
        "answer": doc.answer,
        "source_url": doc.source_url,
        "status": doc.status,
        "version": doc.version,
        "approver": doc.approver,
        "updated_at": doc.updated_at,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
        "updated_at_dt": doc.updated_at_dt.isoformat() if doc.updated_at_dt else None,
        "total_chunks": len(chunk_items),
        "chunks": chunk_items,
        "assets": doc_assets,
    }


@router.put("/documents/{doc_id}", summary="Cập nhật toàn diện tài liệu & tự động nạp lại Vector vào Qdrant")
def update_document(
    doc_id: str,
    doc_update: DocumentUpdate,
    db: Session = Depends(get_db)
):
    """
    Cập nhật nội dung hoặc metadata của tài liệu:
    - Nếu nội dung hoặc tiêu đề thay đổi: Tự động xóa vector cũ, cắt lại Chunks phân cấp và nạp lại Vector Embedding mới lên Qdrant.
    - Nếu chỉ cập nhật trạng thái/chủ đề: Đồng bộ payload tương ứng trên Qdrant.
    """
    updated_doc = ingestion_service.update_document_content(db, doc_id, doc_update)
    if not updated_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu để cập nhật")
    
    return {
        "message": "Cập nhật tài liệu và đồng bộ Vector Qdrant thành công!",
        "document_id": updated_doc.id,
        "title": updated_doc.title,
        "topic": updated_doc.topic,
        "sub_topic": updated_doc.sub_topic,
        "status": updated_doc.status,
        "version": updated_doc.version,
        "updated_at": updated_doc.updated_at,
        "total_chunks": len(updated_doc.chunks) if updated_doc.chunks else 0,
    }


@router.delete("/documents/{doc_id}", summary="Xóa tài liệu khỏi hệ thống")
def delete_document(doc_id: str, db: Session = Depends(get_db)):
    """Xóa hoàn toàn tài liệu khỏi Postgres và Qdrant Cloud."""
    outcome = ingestion_service.delete_document(db, doc_id)
    if not outcome:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu để xóa")
    return {
        "message": "Đã xóa tài liệu; việc dọn vector đã được ghi nhận.",
        "document_id": doc_id,
        "cleanup_status": outcome.cleanup_status,
    }


@router.post("/documents/batch-delete", response_model=BatchDeleteResponse, summary="Xóa hàng loạt tài liệu khỏi hệ thống")
def delete_documents_batch_endpoint(
    req: BatchDeleteRequest,
    db: Session = Depends(get_db)
):
    """
    Xóa nhiều tài liệu cùng một lúc:
    - Xóa toàn bộ văn bản và các chunk con trong PostgreSQL.
    - Xóa toàn bộ vector points liên quan trên Qdrant Cloud theo batch.
    """
    if not req.document_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Danh sách ID tài liệu cần xóa không được để trống."
        )

    outcome = ingestion_service.delete_documents_batch(db, req.document_ids)
    return BatchDeleteResponse(
        message=f"Đã xóa thành công {outcome.deleted_count} tài liệu; việc dọn vector đã được ghi nhận.",
        deleted_count=outcome.deleted_count,
        deleted_ids=req.document_ids,
        cleanup_status=outcome.cleanup_status,
    )


@router.post("/sync-brands", summary="Đồng bộ danh bạ thương hiệu mới từ Rentzy API")
def sync_brands_endpoint(
    background_tasks: BackgroundTasks,
    _admin: str = Depends(verify_admin_access),
):
    """
    Kích hoạt đồng bộ danh sách thương hiệu mới từ Rentzy API (https://api.rentzy.vn/v1/brand):
    - Quét các brand được API và catalog Rentzy tham chiếu rồi lưu vào PostgreSQL.
    - Được bảo mật bằng phiên đăng nhập Admin.
    """
    from app.services.rentzy_brands import rentzy_brand_service
    from app.services.sync_coordinator import sync_coordinator
    if sync_coordinator.active():
        return {"accepted": False, "reason": "other_sync_running", "active_sync": sync_coordinator.active()}
    if not rentzy_brand_service.claim_sync():
        current = rentzy_brand_service.sync_status()
        return {
            "accepted": False,
            "reason": "sync_already_running",
            **current,
        }
    background_tasks.add_task(
        rentzy_brand_service.sync_new_brands,
        already_claimed=True,
    )
    return {
        "accepted": True,
        "message": "Đã bắt đầu đồng bộ registry thương hiệu ở background.",
    }


@router.get("/sync-brands/status", summary="Trạng thái registry thương hiệu persistent")
def sync_brands_status_endpoint(_admin: str = Depends(verify_admin_access)):
    from app.services.rentzy_brands import rentzy_brand_service
    return rentzy_brand_service.sync_status()

