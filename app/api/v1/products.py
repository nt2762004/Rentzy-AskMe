"""
Product Visual Search API Endpoint.
Cung cấp API tìm kiếm trang phục bằng hình ảnh kết hợp lọc giá, size và danh mục.
"""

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
from app.services.sync_coordinator import sync_coordinator
from app.agents.product.graph import run as run_catalog_agent
from app.agents.product.constraints import parse_user_constraints
from app.services.session import session_service
from app.services.consultation_export import enqueue_update
from app.services.turn_orchestrator import run_turn_tasks
from app.graph.dialogue_graph import dialogue_graph
from app.core.config import settings
from app.core.observability import log_agent_event, set_trace_session
from app.schemas.product import VisualSearchResponse, ProductCard, RecommendationProductCard

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/products", tags=["Product Visual Search"])

MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024  # 5MB


@router.post("/catalog-sync", summary="Đồng bộ fingerprint từ catalog Rentzy")
def sync_catalog_fingerprints(
    background_tasks: BackgroundTasks,
    force_refresh: bool = False,
    _admin: bool = Depends(verify_admin_access),
):
    if catalog_sync_service.status().get("running"):
        return {"accepted": False, "reason": "sync_already_running", **catalog_sync_service.status()}
    if sync_coordinator.active():
        return {"accepted": False, "reason": "other_sync_running", "active_sync": sync_coordinator.active()}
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
    if sync_coordinator.active():
        return {"accepted": False, "reason": "other_sync_running", "active_sync": sync_coordinator.active()}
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
def visual_product_search(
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
    set_trace_session(session_id)
    t_start = time.perf_counter()
    log_agent_event(
        logger, "inbound", "visual_search_received",
        message_chars=len(message or ""), has_image=True,
    )
    try:
        # 1. Đọc và kiểm tra kích thước file
        raw_bytes = image.file.read(MAX_IMAGE_SIZE_BYTES + 1)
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

        log_agent_event(
            logger, "preprocess", "image_validated",
            image_kb=len(clean_bytes) // 1024,
            duration_ms=round((time.perf_counter() - t_start) * 1000, 2),
        )
        log_agent_event(
            logger, "decision", "visual_constraints_parsed",
            has_constraints=any(constraints.get(key) for key in ("min_price", "max_price", "size", "color", "category")),
        )

        # 4. Xử lý ảnh trực tiếp trong bộ nhớ (Zero-Disk Storage)
        # Không lưu file ảnh vào ổ đĩa máy chủ nhằm tối ưu deploy trên Cloud/Container (Render/Vercel)
        image_url: Optional[str] = None

        # 5. Ghi tin nhắn user vào Session Store
        if message and message.strip():
            user_text = f"[Người dùng đã gửi 1 ảnh] {message.strip()}"
        else:
            user_text = "Người dùng đã gửi 1 ảnh"
        session_service.set_pending_visual_selection(session_id, [])
        session_service.add_message(session_id, role="user", content=user_text, image_url=None)

        # 6. Chuyển giao toàn quyền xử lý ảnh cho CatalogAgent trong LangGraph
        agent_input = {
            "session_id": session_id,
            "message": message or "Phân tích và tư vấn giúp mình mẫu trang phục trong ảnh này nhé",
            "image_bytes": clean_bytes,
            "image_mime_type": detected_mime,
            "collect_evidence": True,
        }
        agent_output = run_catalog_agent(agent_input)

        reply_message = ""
        suggested_options = agent_output.get("suggested_options")
        max_results = max(1, min(int(limit or 4), 8))
        products = (agent_output.get("products") or [])[:max_results]
        recommendation_products = (
            agent_output.get("recommendation_products") or []
        )[:max_results]
        visual_result_type = agent_output.get("visual_result_type")
        visual_search_issue = agent_output.get("visual_search_issue")
        response = VisualSearchResponse(
            session_id=session_id,
            intent="product_search",
            intent_title="Tư vấn Trang phục bằng Hình ảnh",
            reply_message=reply_message,
            visual_result_type=visual_result_type,
            visual_search_issue=visual_search_issue,
            total_found=len(products),
            products=products,
            recommendation_products=recommendation_products,
            suggested_options=suggested_options,
            image_url=image_url,
            handled_by="catalog_agent",
            offer_contact=False,
        )
        products = [card.model_dump(mode="json") for card in response.products]
        recommendation_products = [card.model_dump(mode="json") for card in response.recommendation_products]

        # 7. Lưu toàn bộ nhóm sản phẩm để câu hỏi trong cùng lượt có thể tham chiếu
        # theo mã, tên, thương hiệu hoặc thứ tự hiển thị.
        contextual_products = (
            [{**item, "display_kind": "matched"} for item in products]
            + [{**item, "display_kind": "recommendation"} for item in recommendation_products]
        )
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

        # Keep only catalog-backed products that were displayed. The user may
        # request consultation about one of them later; image search itself
        # neither invites contact nor needs a second image-model call.
        if contextual_products and visual_result_type in (
            "exact_match", "similar_match", "no_confident_match"
        ):
            session_service.record_visual_search(session_id, visual_result_type, products, recommendation_products)

        current = session_service.get_session(session_id)
        # The full cards stay in the response and Redis. The final writer only
        # needs the match identity here; details requested in the same message
        # arrive separately as verified facts from the corresponding agent.
        reply_card_fields = (
            "product_id",
            "name",
            "brand_name",
            "match_type",
            "similarity_score",
            "is_coming",
            "availability_status",
        )
        def reply_cards(cards):
            return [
                {key: card[key] for key in reply_card_fields if card.get(key) is not None}
                for card in cards
            ]
        turn_output = run_turn_tasks(
            session_id, message or "", dialogue_graph.invoke,
            profile=current.user_profile,
            visual_search_completed=True,
            initial_evidence={
                "kind": "visual_search", "status": visual_result_type or "unavailable",
                "visual_search_issue": visual_search_issue,
                "products": reply_cards(products),
                "recommendation_products": reply_cards(recommendation_products),
            },
            record_asked=session_service.record_asked_products,
        )
        reply_message = turn_output["reply_message"]
        raw_segments = turn_output.get("reply_segments") or []
        reply_segments = [str(seg).strip() for seg in raw_segments if str(seg or "").strip()]
        if not reply_segments and reply_message:
            reply_segments = [reply_message]
        response.reply_message = reply_message
        response.reply_segments = reply_segments or None
        response.reply_segment_attachments = turn_output.get("reply_segment_attachments")
        response.reply_error = turn_output.get("reply_error")
        response.actions = turn_output.get("actions") or []
        response.require_contact_info = bool(turn_output.get("require_contact_info"))
        response.offer_contact = bool(turn_output.get("offer_contact"))
        response.suggested_options = turn_output.get("suggested_options") or suggested_options
        response.has_contact_info = session_service.get_session(session_id).has_contact_info
        for item in turn_output.get("products") or []:
            try:
                extra = RecommendationProductCard(
                    **{**item, "similarity_score": item.get("similarity_score") or 0.0,
                       "recommendation_reason": "Kết quả tìm thêm từ catalog Rentzy"},
                )
            except Exception:
                continue
            if not any(card.product_id == extra.product_id for card in response.products + response.recommendation_products):
                response.recommendation_products.append(extra)

        if reply_message:
            session_service.add_message(
                session_id,
                role="assistant",
                content=reply_message,
                intent="product_search",
                segments=reply_segments or None,
            )

        if session_service.get_session(session_id).consultation_requested:
            try:
                enqueue_update(session_id)
            except Exception:
                logger.exception("[ConsultationExport:EnqueueVisualFailed] Session=%s", session_id)

        elapsed_total_ms = (time.perf_counter() - t_start) * 1000
        log_agent_event(
            logger, "outbound", "visual_search_response_ready",
            result_status=visual_result_type or "unavailable",
            products=len(response.products), recommendations=len(response.recommendation_products),
            reply_chars=len(reply_message), duration_ms=round(elapsed_total_ms, 2),
        )

        return response

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[VisualSearchAPI:Error] type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Tạm thời chưa thể xử lý tìm kiếm hình ảnh. Nàng vui lòng thử lại sau ạ.",
        )
