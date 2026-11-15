"""
Product Visual Search API Endpoint.
Cung cấp API tìm kiếm trang phục bằng hình ảnh kết hợp lọc giá, size và danh mục.
"""

import asyncio
import re
import time
import uuid
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, BackgroundTasks, Depends, Header, UploadFile, File, Form, HTTPException, status

from app.core.auth import require_session_access, verify_admin_access, validate_session_token
from app.services.embedder import validate_and_process_image
from app.services.catalog_sync import catalog_sync_service
from app.services.catalog_visual_retrieval import catalog_visual_retrieval_service
from app.agents.product.graph import run as run_catalog_agent
from app.agents.product.constraints import parse_user_constraints
from app.services.session import session_service
from app.services.consultation_export import enqueue_update, export_enabled
from app.core.config import settings
from app.schemas.product import VisualSearchResponse, ProductCard

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/products", tags=["Product Visual Search"])

MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024  # 5MB


def _is_fashion_image_for_offer(image_bytes: bytes, mime_type: str) -> bool:
    """Only classify uncertain no-match results; catalog matches are already clothing evidence."""
    if not settings.GEMINI_API_KEY:
        return False
    from google.genai import types
    from app.services.llm import llm_service
    try:
        response = llm_service.generate_content(
            contents=[
                "Ảnh này có hiển thị rõ trang phục/quần áo để khách hỏi thuê không? Chỉ trả YES hoặc NO.",
                types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
            ],
            primary_model=settings.VISUAL_LLM_MODEL_NAME,
            fallback_models=settings.VISUAL_LLM_FALLBACK_MODELS,
            timeout=15.0,
        )
        return (response.text or "").strip().upper() == "YES"
    except Exception:
        logger.exception("[ConsultationExport:FashionClassificationUnavailable]")
        return False


@router.post("/catalog-sync", summary="Đồng bộ fingerprint từ catalog Rentzy")
def sync_catalog_fingerprints(
    background_tasks: BackgroundTasks,
    force_refresh: bool = False,
    _admin: bool = Depends(verify_admin_access),
):
    if catalog_sync_service.status().get("running"):
        return {"accepted": False, "reason": "sync_already_running", **catalog_sync_service.status()}
    background_tasks.add_task(
        catalog_sync_service.sync_catalog,
        force_refresh=force_refresh,
    )
    return {"accepted": True, "message": "Đã bắt đầu đồng bộ catalog fingerprint ở background"}


@router.get("/catalog-sync-status", summary="Trạng thái catalog fingerprint")
def catalog_sync_status(_admin: bool = Depends(verify_admin_access)):
    return catalog_sync_service.status()


@router.post("/catalog-visual-sync", summary="Đồng bộ Gemini embedding và NumPy catalog matrix")
def sync_catalog_visual_retrieval(
    background_tasks: BackgroundTasks,
    max_products: Optional[int] = None,
    _admin: bool = Depends(verify_admin_access),
):
    current = catalog_visual_retrieval_service.status()
    if current.get("running"):
        return {"accepted": False, "reason": "sync_already_running", **current}
    background_tasks.add_task(
        catalog_visual_retrieval_service.sync,
        max_products=max_products,
    )
    return {
        "accepted": True,
        "message": "Đã bắt đầu đồng bộ embedding catalog và dựng NumPy matrix",
        "max_products": max_products,
    }


@router.get("/catalog-visual-sync-status", summary="Trạng thái Gemini embedding và NumPy matrix")
def catalog_visual_sync_status(_admin: bool = Depends(verify_admin_access)):
    return catalog_visual_retrieval_service.status()



@router.post(
    "/visual-search",
    summary="Tìm kiếm trang phục bằng hình ảnh (Multimodal Visual Search)",
    response_model=VisualSearchResponse,
)
async def visual_product_search(
    x_rentzy_session_token: str | None = Header(default=None, alias="X-Rentzy-Session-Token"),
    image: UploadFile = File(..., description="File hình ảnh trang phục (PNG, JPG, WEBP, tối đa 5MB)"),
    session_id: str = Form(..., description="Mã phiên hội thoại (UUID)"),
    message: Optional[str] = Form(None, description="Yêu cầu / câu hỏi đi kèm"),
    limit: int = Form(4, description="Số lượng sản phẩm tối đa trả về"),
):
    """
    Tiếp nhận ảnh trang phục khách hàng tải lên:
    1. Xác thực file (MIME type, giới hạn dung lượng < 5MB).
    2. Ưu tiên fingerprint để xác minh ảnh catalog gốc.
    3. Dùng Gemini embedding 768 chiều và NumPy matrix để recall toàn catalog.
    4. Chỉ dùng VLM cho ứng viên mơ hồ; Google Lens là external fallback.
    5. Lưu vector ảnh vào session để phục vụ câu hỏi nối tiếp (follow-up).
    6. Trả về danh sách thẻ sản phẩm cùng câu trả lời tư vấn tự nhiên.
    """
    require_session_access(session_id, x_rentzy_session_token)
    t_start = time.perf_counter()
    try:
        # 1. Đọc và kiểm tra kích thước file
        raw_bytes = await image.read()
        if len(raw_bytes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tệp hình ảnh rỗng (0 bytes). Vui lòng chọn ảnh hợp lệ.",
            )

        if len(raw_bytes) > MAX_IMAGE_SIZE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dung lượng tệp vượt quá giới hạn cho phép (tối đa {MAX_IMAGE_SIZE_BYTES // (1024*1024)}MB).",
            )

        # 2. Xác thực cấu trúc ảnh qua Pillow
        try:
            clean_bytes, detected_mime = validate_and_process_image(raw_bytes)
        except ValueError as val_err:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(val_err),
            )

        # 3. Trích xuất ràng buộc bổ sung từ text (nếu có)
        constraints = parse_user_constraints(message)

        # Logging định dạng cây đồng bộ với Supervisor & Agents hiện tại
        logger.info(
            "\n============================================================\n"
            "[CatalogVisualAgent:Inbound] Session=%s | Message='%s' | Image=%s (%d KB)",
            session_id,
            message or "[Chỉ gửi ảnh]",
            image.filename or "uploaded.png",
            len(raw_bytes) // 1024,
        )
        logger.info(
            "  ├── [VisualSearch:Constraints] Ngân sách: %s | Size: %s | Màu: %s | Danh mục: %s",
            f"<= {constraints['max_price']:,}đ" if constraints['max_price'] else "Tất cả",
            constraints["size"] or "Tất cả",
            constraints["color"] or "Tất cả",
            constraints["category"] or "Tất cả",
        )

        # 4. Xử lý ảnh trực tiếp trong bộ nhớ (Zero-Disk Storage)
        # Không lưu file ảnh vào ổ đĩa máy chủ nhằm tối ưu deploy trên Cloud/Container (Render/Vercel)
        logger.info("  ├── [VisualSearch:Memory] Đã nạp ảnh thành công (%d KB) -> Xử lý trực tiếp trong RAM (Zero-Disk)", len(clean_bytes) // 1024)
        image_url: Optional[str] = None

        # 5. Ghi tin nhắn user vào Session Store
        if message and message.strip():
            user_text = f"[Người dùng đã gửi 1 ảnh] {message.strip()}"
        else:
            user_text = "Người dùng đã gửi 1 ảnh"
        session_service.add_message(session_id, role="user", content=user_text, image_url=None)

        # 6. Chuyển giao toàn quyền xử lý ảnh cho CatalogAgent trong LangGraph
        agent_input = {
            "session_id": session_id,
            "message": message or "Phân tích và tư vấn giúp mình mẫu trang phục trong ảnh này nhé",
            "image_bytes": clean_bytes,
            "image_mime_type": detected_mime,
        }
        agent_output = run_catalog_agent(agent_input)

        reply_message = agent_output.get("reply_message") or "Rentzy đã nhận được bức ảnh từ Nàng!"
        suggested_options = agent_output.get("suggested_options")
        max_results = max(1, min(int(limit or 4), 8))
        products = (agent_output.get("products") or [])[:max_results]
        recommendation_products = (
            agent_output.get("recommendation_products") or []
        )[:max_results]
        visual_result_type = agent_output.get("visual_result_type")

        # 7. Ghi tin nhắn assistant vào Session Store
        session_service.add_message(
            session_id,
            role="assistant",
            content=reply_message,
            intent="product_search",
        )

        # 8. Lưu toàn bộ nhóm sản phẩm để các câu hỏi tiếp theo có thể tham chiếu
        # theo mã, tên, thương hiệu hoặc thứ tự hiển thị.
        contextual_products = products or recommendation_products
        if contextual_products:
            session_service.add_product_context(
                session_id,
                contextual_products,
                source=(
                    "visual_recommendation"
                    if recommendation_products and not products
                    else "visual_search"
                ),
            )
        elif agent_output.get("focused_product"):
            session_service.set_focused_product(session_id, agent_output["focused_product"])

        # A resolved catalog result or a valid no-match is a clothing-image result.
        # Unknown/failed vision results do not trigger contact collection.
        fashion_result = visual_result_type in ("exact_match", "similar_match")
        if visual_result_type == "no_confident_match":
            fashion_result = await asyncio.to_thread(_is_fashion_image_for_offer, clean_bytes, detected_mime)
        if fashion_result:
            session_service.record_visual_search(session_id, visual_result_type, products, recommendation_products)
            try:
                current = session_service.get_session(session_id)
                if (current.has_contact_info and current.user_profile
                        and isinstance(x_rentzy_session_token, str)
                        and validate_session_token(session_id, x_rentzy_session_token)):
                    from app.services.consultation_export import enqueue_contact
                    profile = current.user_profile
                    enqueue_contact(session_id, phone=profile["phone"], name=profile.get("name"), email=profile.get("email"))
                else:
                    enqueue_update(session_id)
            except Exception:
                logger.exception("[ConsultationExport:EnqueueVisualFailed] Session=%s", session_id)
        offer_contact = bool(
            fashion_result and export_enabled()
            and session_service.mark_contact_invited(session_id)
        )

        elapsed_total_ms = (time.perf_counter() - t_start) * 1000
        logger.info(
            "  └── [CatalogVisualAgent:Done] Hoàn tất qua CatalogAgent sau %.1fms\n"
            "============================================================",
            elapsed_total_ms,
        )

        return VisualSearchResponse(
            session_id=session_id,
            intent="product_search",
            intent_title="Tư vấn Trang phục bằng Hình ảnh",
            reply_message=reply_message,
            visual_result_type=visual_result_type,
            total_found=len(products),
            products=products,
            recommendation_products=recommendation_products,
            suggested_options=suggested_options,
            image_url=image_url,
            handled_by="catalog_agent",
            offer_contact=offer_contact,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"[VisualSearchAPI:Error] Lỗi xử lý visual search: {exc}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi xử lý tìm kiếm hình ảnh: {str(exc)}",
        )
