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
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, status
from google import genai

from app.core.config import settings
from app.services.embedder import validate_and_process_image, embedding_service
from app.services.product_search import visual_product_search_service
from app.agents.product.graph import run as run_catalog_agent
from app.agents.product.constraints import parse_user_constraints
from app.services.session import session_service
from app.schemas.product import VisualSearchResponse, ProductCard

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/products", tags=["Product Visual Search"])

MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024  # 5MB



@router.post(
    "/visual-search",
    summary="Tìm kiếm trang phục bằng hình ảnh (Multimodal Visual Search)",
    response_model=VisualSearchResponse,
)
async def visual_product_search(
    image: UploadFile = File(..., description="File hình ảnh trang phục (PNG, JPG, WEBP, tối đa 5MB)"),
    session_id: str = Form(..., description="Mã phiên hội thoại (UUID)"),
    message: Optional[str] = Form(None, description="Yêu cầu / câu hỏi đi kèm"),
    limit: int = Form(4, description="Số lượng sản phẩm tối đa trả về"),
):
    """
    Tiếp nhận ảnh trang phục khách hàng tải lên:
    1. Xác thực file (MIME type, giới hạn dung lượng < 5MB).
    2. Gọi Gemini Embedding (gemini-embedding-2) sinh vector thị giác 3072 chiều.
    3. Tìm kiếm trong Qdrant collection `rentzy_product_images`.
    4. Khử trùng lặp sản phẩm & áp dụng bộ lọc ngân sách / size nếu khách có nêu.
    5. Lưu vector ảnh vào session để phục vụ câu hỏi nối tiếp (follow-up).
    6. Trả về danh sách thẻ sản phẩm cùng câu trả lời tư vấn tự nhiên.
    """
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

        # 4. Lưu file ảnh vào static/uploads/chat để duy trì lịch sử hội thoại
        image_url: Optional[str] = None
        try:
            ext = ".jpg"
            if detected_mime == "image/png":
                ext = ".png"
            elif detected_mime == "image/webp":
                ext = ".webp"

            safe_sess = re.sub(r"[^a-zA-Z0-9_-]", "", session_id)[:32] or "sess"
            filename = f"{safe_sess}_{int(time.time())}_{uuid.uuid4().hex[:8]}{ext}"
            chat_uploads_dir = Path(__file__).resolve().parents[3] / "static" / "uploads" / "chat"
            chat_uploads_dir.mkdir(parents=True, exist_ok=True)
            img_dest = chat_uploads_dir / filename
            img_dest.write_bytes(clean_bytes)
            image_url = f"/static/uploads/chat/{filename}"
            logger.info("  ├── [VisualSearch:Saved] Đã lưu ảnh vào: %s", image_url)
        except Exception as save_err:
            logger.warning("[VisualSearch:SaveError] Không thể lưu file ảnh tĩnh: %s", save_err)

        # 5. Ghi tin nhắn user vào Session Store kèm image_url
        user_text = message or "[Đã gửi một hình ảnh trang phục]"
        session_service.add_message(session_id, role="user", content=user_text, image_url=image_url)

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

        # 7. Ghi tin nhắn assistant vào Session Store
        session_service.add_message(
            session_id,
            role="assistant",
            content=reply_message,
            intent="product_search",
        )

        # 8. Lưu focused_product vào Session Store nếu có nhận diện mẫu trang phục
        if agent_output.get("focused_product"):
            session_service.set_focused_product(session_id, agent_output["focused_product"])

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
            total_found=0,
            products=[],
            suggested_options=suggested_options,
            image_url=image_url,
            handled_by="catalog_agent",
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"[VisualSearchAPI:Error] Lỗi xử lý visual search: {exc}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi xử lý tìm kiếm hình ảnh: {str(exc)}",
        )
