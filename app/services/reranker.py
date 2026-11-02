"""
Visual Product Reranker Service for Rentzy.
Sử dụng Gemini Multimodal LLM để thực hiện Two-Stage Reranking cho tìm kiếm trang phục thị giác:
- Stage 1 (Qdrant): Thu hồi ứng viên thô theo Cosine Similarity của vector nhúng.
- Stage 2 (Gemini Reranker): Đánh giá chi tiết phom dáng, chất liệu (ren/lụa/voan), đường cắt may,
  màu sắc và yêu cầu kèm theo của khách để xếp hạng lại độ tương đồng thực tế.
"""

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional
from google.genai import types

from app.core.config import settings
from app.services.llm import llm_service
from app.services.embedder import validate_and_process_image

logger = logging.getLogger(__name__)


class VisualProductReranker:
    """Service Rerank đa phương thức (Multimodal Reranker) cho thời trang."""

    def __init__(self):
        pass

    def rerank_products(
        self,
        image_bytes: bytes,
        candidates: List[Dict[str, Any]],
        user_message: Optional[str] = None,
        top_k: int = 4,
    ) -> List[Dict[str, Any]]:
        """
        Đánh giá và sắp xếp lại danh sách ứng viên dựa trên ảnh gốc của khách và thông tin sản phẩm.
        Nếu gặp sự cố hoặc candidates <= 1, tự động fallback về thứ tự Cosine ban đầu.
        """
        if not candidates:
            return []

        start_time = time.perf_counter()

        try:
            # 1. Xác thực và chuẩn hóa ảnh
            clean_bytes, mime_type = validate_and_process_image(image_bytes)

            # 2. Xây dựng prompt mô tả các ứng viên
            candidate_texts = []
            for idx, c in enumerate(candidates, 1):
                pid = c.get("product_id", "")
                name = c.get("name", "")
                cat = c.get("category", "")
                color = c.get("color", "")
                price = c.get("rental_price", 0)
                sizes = ", ".join(c.get("available_sizes") or []) or "Freesize"
                desc = c.get("description", "")
                cosine = c.get("similarity_score", 0.0)

                candidate_texts.append(
                    f"{idx}. [ID: {pid}] {name}\n"
                    f"   - Phân loại: {cat} | Màu: {color} | Size: {sizes}\n"
                    f"   - Giá thuê: {price:,}đ | Điểm vector gốc: {cosine}\n"
                    f"   - Mô tả: {desc}"
                )

            candidates_block = "\n".join(candidate_texts)
            req_text = user_message.strip() if user_message else "Không có ghi chú thêm."

            system_instruction = (
                "Bạn là Giám đốc Thời trang và Chuyên gia Stylist cao cấp của Rentzy Việt Nam. "
                "Nhiệm vụ của bạn là so sánh bức ảnh trang phục do khách hàng tải lên với danh sách "
                "các mẫu váy ứng viên của Rentzy và đánh giá độ tương quan thực tế về phong cách."
            )

            prompt = (
                f"Yêu cầu / Ghi chú từ khách hàng: \"{req_text}\"\n\n"
                f"Danh sách ứng viên từ kho sản phẩm Rentzy:\n"
                f"{candidates_block}\n\n"
                "TIÊU CHÍ ĐÁNH GIÁ (Thang điểm 0 - 100):\n"
                "1. Xác định loại ảnh:\n"
                "   - Nếu ảnh KHÔNG PHẢI là trang phục/váy đầm (ví dụ: ảnh chụp màn hình website/chatbot/app, phong cảnh, thú cưng, tài liệu, đồ vật khác...):\n"
                "     + Đặt is_clothing_image = false\n"
                "     + image_summary = mô tả chính xác ảnh (ví dụ: 'Ảnh chụp màn hình website Rentzy', 'Ảnh phong cảnh', 'Ảnh giao diện ứng dụng')\n"
                "     + Đặt điểm score rất thấp (10 - 25) cho các sản phẩm và nêu rõ trong reason: 'Ảnh tải lên là ... không phải ảnh trang phục'.\n"
                "   - Nếu ảnh LÀ trang phục / váy / đầm / set đồ thời trang:\n"
                "     + Đặt is_clothing_image = true\n"
                "     + image_summary = mô tả ngắn về mẫu đầm (ví dụ: 'Đầm dạ hội ren hoa kem cúp ngực')\n"
                "     + Đánh giá độ tương quan theo thang điểm chuẩn.\n"
                "2. Phom dáng & Kiểu thiết kế: Độ dài (ngắn, midi, maxi), dáng cúp ngực, cổ áo, xẻ tà, hở lưng...\n"
                "3. Chất liệu & Họa tiết: Ren hoa, lụa satin, voan tơ, đính kết, đầm dạ hội...\n"
                "4. Tông màu sắc: Mức độ tương đồng về tông màu và sắc thái với bức ảnh.\n"
                "5. Khớp với yêu cầu text (nếu khách có chỉ định cụ thể).\n"
                "6. ĐỐI CHIẾU THỜI TRANG ĐA GÓC & ẢNH GHÉP (COMPOSITE / IN-THE-WILD):\n"
                "   - Ảnh khách gửi có thể là ảnh chụp ngoài đời thực (ngoại cảnh, gương selfie, sự kiện, góc chụp khác) trong khi ảnh Rentzy là ảnh ghép 2 góc (mặt trước/mặt sau) hoặc ảnh studio ma-nơ-canh.\n"
                "   - Hãy tập trung đối chiếu cấu trúc cắt may thời trang cốt lõi (Garment Anatomy): Phom thân trên (corset nẹp gọng ren...), kết cấu thân dưới (chân váy lụa drape xếp nếp, xẻ tà...), hoa văn và đường cắt may.\n"
                "   - Bỏ qua khuôn mặt người mẫu, màu da hay bối cảnh nền. Nếu một trong các khung hình thể hiện cùng mẫu thiết kế, hãy tự tin chấm điểm cao (90 - 100 điểm) và giải thích chi tiết trong reason.\n\n"
                "Hãy trả về duy nhất một chuỗi JSON theo cấu trúc sau (không kèm markdown khác):\n"
                "{\n"
                "  \"is_clothing_image\": true,\n"
                "  \"image_summary\": \"Mô tả ngắn gọn về ảnh (VD: Đầm dạ hội ren kem hoặc Ảnh chụp màn hình website Rentzy)\",\n"
                "  \"reranked_products\": [\n"
                "    {\n"
                "      \"product_id\": \"MÃ_SẢN_PHẨM\",\n"
                "      \"score\": 95,\n"
                "      \"reason\": \"Lý do ngắn gọn\"\n"
                "    }\n"
                "  ]\n"
                "}"
            )

            image_part = types.Part.from_bytes(data=clean_bytes, mime_type=mime_type)
            contents = [image_part, prompt]

            config = types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.1,
                response_mime_type="application/json",
            )

            # 3. Gọi Gemini với cơ chế tự động Failover
            response = llm_service.generate_content(
                contents=contents,
                config=config,
            )

            elapsed_ms = (time.perf_counter() - start_time) * 1000

            # 4. Phân tích kết quả JSON
            response_text = response.text or "{}"
            data = json.loads(response_text)
            is_clothing_image = bool(data.get("is_clothing_image", True))
            image_summary = str(data.get("image_summary", "")).strip()
            rerank_items = data.get("reranked_products", [])

            if not rerank_items:
                logger.warning("  └── [VisualSearch:Reranker] JSON rerank rỗng, giữ nguyên thứ tự Qdrant")
                for c in candidates[:top_k]:
                    c["is_clothing_image"] = is_clothing_image
                    c["image_summary"] = image_summary
                return candidates[:top_k]

            # Tạo map điểm số mới
            score_map: Dict[str, Dict[str, Any]] = {}
            for item in rerank_items:
                raw_pid = item.get("product_id")
                if raw_pid is not None:
                    pid_str = str(raw_pid).strip()
                    raw_score = float(item.get("score", 70))
                    # Chuẩn hóa về khoảng [0.10, 0.99]
                    norm_score = round(max(0.0, min(100.0, raw_score)) / 100.0, 4)
                    score_map[pid_str] = {
                        "rerank_score": norm_score,
                        "rerank_reason": item.get("reason", "Phong cách tương đồng"),
                    }

            # Safeguard cho trường hợp chỉ có 1 ứng viên: nếu LLM trả về kết quả nhưng mã ID lệch format
            if len(candidates) == 1 and rerank_items:
                single_pid = str(candidates[0]["product_id"]).strip()
                if single_pid not in score_map:
                    first_item = rerank_items[0]
                    raw_sc = float(first_item.get("score", 70))
                    score_map[single_pid] = {
                        "rerank_score": round(max(0.0, min(100.0, raw_sc)) / 100.0, 4),
                        "rerank_reason": first_item.get("reason", "Mẫu thiết kế tương đồng"),
                    }

            # Cập nhật điểm cho ứng viên (chuẩn hóa key thành string)
            candidate_dict = {str(c["product_id"]).strip(): dict(c) for c in candidates}
            reranked_list = []

            for pid_str, rank_info in score_map.items():
                if pid_str in candidate_dict:
                    prod = candidate_dict.pop(pid_str)
                    # Gán điểm mới và lưu điểm cosine cũ
                    prod["original_cosine_score"] = prod.get("similarity_score", 0.0)
                    prod["similarity_score"] = rank_info["rerank_score"]
                    prod["rerank_score"] = rank_info["rerank_score"]
                    prod["rerank_reason"] = rank_info["rerank_reason"]
                    prod["is_clothing_image"] = is_clothing_image
                    prod["image_summary"] = image_summary
                    reranked_list.append(prod)

            # Các sản phẩm không được LLM xếp hạng (nếu có) sẽ đưa về cuối
            for rem_prod in candidate_dict.values():
                rem_prod["original_cosine_score"] = rem_prod.get("similarity_score", 0.0)
                rem_prod["is_clothing_image"] = is_clothing_image
                rem_prod["image_summary"] = image_summary
                reranked_list.append(rem_prod)

            # Sắp xếp lại theo điểm rerank giảm dần
            reranked_list.sort(key=lambda x: x.get("similarity_score", 0.0), reverse=True)
            final_top = reranked_list[:top_k]

            for p in final_top:
                p["is_clothing_image"] = is_clothing_image
                p["image_summary"] = image_summary

            logger.info("  ├── [VisualSearch:Reranker] Multimodal Rerank hoàn tất trong %.1fms (is_clothing=%s, summary='%s'):", elapsed_ms, is_clothing_image, image_summary)
            for idx, p in enumerate(final_top, 1):
                orig_score = p.get("original_cosine_score", 0.0)
                new_score = p.get("similarity_score", 0.0)
                reason = p.get("rerank_reason", "")
                logger.info(
                    "  │     • #%d [%s] %s | Điểm Rerank: %.2f (Cosine cũ: %.4f) | Ghi chú: %s",
                    idx,
                    p["product_id"],
                    p["name"],
                    new_score,
                    orig_score,
                    reason,
                )

            return final_top

        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            logger.warning(
                "  └── [VisualSearch:Reranker:Fallback] Lỗi Rerank (%s sau %.1fms) -> Tự động Fallback về Cosine Qdrant",
                exc,
                elapsed_ms,
            )
            for c in candidates[:top_k]:
                c.setdefault("is_clothing_image", True)
                c.setdefault("image_summary", "")
            return candidates[:top_k]


visual_product_reranker = VisualProductReranker()
