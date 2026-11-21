"""
Visual Product Reranker Service for Rentzy.
Sử dụng Gemini Multimodal LLM để thực hiện Two-Stage Reranking cho tìm kiếm trang phục thị giác:
- Stage 1 (Qdrant): Thu hồi ứng viên thô theo Cosine Similarity của vector nhúng.
- Stage 2 (Gemini Reranker): Đánh giá chi tiết phom dáng, chất liệu (ren/lụa/voan), đường cắt may,
  màu sắc và yêu cầu kèm theo của khách để xếp hạng lại độ tương đồng thực tế.
"""

import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, List, Literal, Optional
import httpx
from google.genai import types

from app.core.config import settings
from app.services.llm import llm_service
from app.services.embedder import validate_and_process_image

logger = logging.getLogger(__name__)


class RerankResult(list[Dict[str, Any]]):
    """List-compatible rerank output with explicit verification status."""

    def __init__(
        self,
        candidates: List[Dict[str, Any]],
        status: Literal["verified", "unusable", "unavailable"],
    ) -> None:
        super().__init__(candidates)
        self.status = status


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
    ) -> RerankResult:
        """
        Đánh giá và sắp xếp lại danh sách ứng viên dựa trên ảnh gốc của khách và thông tin sản phẩm.
        Nếu gặp sự cố hoặc candidates <= 1, tự động fallback về thứ tự Cosine ban đầu.
        """
        if not candidates:
            return RerankResult([], "unusable")

        start_time = time.perf_counter()

        try:
            # 1. Xác thực và chuẩn hóa ảnh
            clean_bytes, mime_type = validate_and_process_image(image_bytes)

            # 2. Xây dựng prompt mô tả các ứng viên
            candidate_texts = []
            for idx, c in enumerate(candidates, 1):
                pid = c.get("product_id", "")
                name = c.get("name", "")
                brand = c.get("brand_name") or c.get("brand") or "Chưa rõ"
                cat = c.get("category", "")
                color = c.get("color", "")
                price = c.get("rental_price", 0)
                sizes = ", ".join(c.get("available_sizes") or []) or "Freesize"
                desc = c.get("description", "")
                cosine = c.get("similarity_score", 0.0)

                candidate_texts.append(
                    f"{idx}. [ID: {pid}] {name} (Thương hiệu: {brand})\n"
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
                "2. Phom dáng & Kiểu thiết kế: Ưu tiên trang phục chính (váy, đầm, áo, chân váy, set đồ) hơn các phụ kiện nhỏ (nón, mũ, túi xách, thắt lưng) khi ảnh thể hiện người mẫu mặc trang phục toàn thân. Đánh giá độ dài (ngắn, midi, maxi), dáng cúp ngực, cổ áo, xẻ tà, hở lưng...\n"
                "3. Chất liệu & Họa tiết: Ren hoa, lụa satin, voan tơ, đính kết, đầm dạ hội...\n"
                "4. Tông màu sắc: Mức độ tương đồng về tông màu và sắc thái với bức ảnh.\n"
                "5. Khớp với yêu cầu text (nếu khách có chỉ định cụ thể).\n"
                "6. ĐỐI CHIẾU THỜI TRANG ĐA GÓC & ẢNH GHÉP (COMPOSITE / IN-THE-WILD):\n"
                "   - Ảnh khách gửi có thể là ảnh chụp ngoài đời thực (ngoại cảnh, gương selfie, sự kiện, góc chụp khác) trong khi ảnh Rentzy là ảnh ghép 2 góc (mặt trước/mặt sau) hoặc ảnh studio ma-nơ-canh.\n"
                "   - Hãy tập trung đối chiếu cấu trúc cắt may thời trang cốt lõi (Garment Anatomy): Phom thân trên (corset nẹp gọng ren...), kết cấu thân dưới (chân váy lụa drape xếp nếp, xẻ tà...), hoa văn và đường cắt may.\n"
                "   - Bỏ qua khuôn mặt người mẫu, màu da hay bối cảnh nền. Nếu một trong các khung hình thể hiện cùng mẫu thiết kế, hãy tự tin chấm điểm cao (90 - 100 điểm) và giải thích chi tiết trong reason.\n"
                "7. ĐỐI CHIẾU BỘ ẢNH LOOKBOOK GỐC & TÍNH LIÊN TỤC CỦA NGƯỜI MẪU / BỐI CẢNH (LOOKBOOK & MODEL CONTINUITY):\n"
                "   - Các thương hiệu đối tác Rentzy thường đăng tải ảnh lookbook chính hãng. Nếu sản phẩm Rentzy có cùng người mẫu, cùng trang phục phối (áo, váy, mũ), cùng phông nền chụp studio, hoặc cùng ký hiệu thương hiệu viết tắt (monogram/logo thêu) với bức ảnh khách hàng gửi, đây là minh chứng 100% sản phẩm đó thuộc chính bộ sưu tập / sản phẩm trong ảnh khách gửi (dù ảnh Rentzy có thể chụp cận cảnh hoặc cắt góc khác). Tự tin chấm 95 - 100 điểm.\n"
                "   - ĐẶC BIỆT VỀ ẢNH LOOKBOOK BỊ CROP (CROPPED LOOKBOOK THUMBNAIL):\n"
                "     + Trên website Rentzy, ảnh đại diện của một số sản phẩm (ví dụ: chân váy, quần) là ảnh chụp lookbook cả set nhưng bị crop khung vuông ở phần thân trên của người mẫu.\n"
                "     + Nếu người mẫu trong ảnh sản phẩm Rentzy là CÙNG MỘT NGƯỜI MẪU, mặc CÙNG trang phục phối lookbook (ví dụ: cùng áo đen cao cổ viền trắng, mũ visor AW) và CÙNG bối cảnh phòng chụp studio với ảnh khách gửi -> ĐÂY CHÍNH LÀ sản phẩm chân váy / trang phục trong bộ lookbook đó của thương hiệu!\n"
                "     + Tuyệt đối không trừ điểm vì ảnh Rentzy crop không thấy gấu váy. Việc trùng khớp 100% người mẫu, bối cảnh và bộ trang phục phối chứng minh đây là sản phẩm chính xác tuyệt đối -> HÃY CHẤM 95 - 100 ĐIỂM.\n"
                "8. ĐỐI CHIẾU SET ĐỒ / PHỐI ĐỒ (OUTFIT & SEPARATES):\n"
                "   - Nếu ảnh khách thể hiện cả set đồ (ví dụ: áo phối cùng chân váy golf, hoặc áo vest phối chân váy công sở), và sản phẩm Rentzy là một món trang phục chính xuất hiện trực tiếp trong set đồ mà người mẫu đang mặc, hãy tự tin chấm điểm cao (90 - 100 điểm) và giải thích rõ món đồ khớp trong set đồ.\n"
                "9. PHÂN BIỆT RÕ RÀNG CÁC CHI TIẾT CẮT MAY KHÁC BIỆT (DESIGN ANATOMY MISMATCH):\n"
                "   - Chú ý quan sát kỹ các chi tiết túi áo/váy, xẻ tà, cạp chun và logo:\n"
                "     + Nếu ảnh khách gửi là chân váy thun trơn có 2 đường xẻ tà nhỏ ở gấu, nhưng sản phẩm ứng viên có 2 túi hộp lớn phía trước, cạp chun sọc khác biệt và không có xẻ tà -> Đây là hai mẫu thiết kế KHÁC NHAU HOÀN TOÀN, chỉ chấm điểm thấp (15 - 35 điểm).\n"
                "     + Nếu trên ảnh khách có ký hiệu/monogram/logo thêu thương hiệu 'AW' / 'Azureway', trong khi sản phẩm ứng viên thuộc thương hiệu khác (ví dụ: 'Hazzys' có logo HAZZYS trên túi) -> Đây không phải sản phẩm đúng, chỉ chấm 20 - 30 điểm.\n"
                "     + Ngược lại, nếu sản phẩm ứng viên thể hiện cùng người mẫu lookbook studio của thương hiệu chính hãng, hãy tự tin chấm 95 - 100 điểm.\n"
                "10. TIÊU CHUẨN PHÂN BIỆT VI MÔ (MICRO-PATTERN & ANATOMY DISCRIMINATION):\n"
                "   - TUYỆT ĐỐI KHÔNG chấm điểm >= 80 chỉ vì cùng thể loại hoặc cùng tông màu (ví dụ: cùng là áo dài suông màu hồng, cùng là đầm dạ hội đen cúp ngực, cùng là áo polo golf thun).\n"
                "   - So sánh kỹ lưỡng chi tiết bề mặt vải và hoa văn thêu/in:\n"
                "     + Nếu ảnh khách gửi có hoa văn thêu/đính kết/họa tiết in rải rác trên thân áo, nhưng sản phẩm ứng viên là vải trơn (solid fabric), không có hoa văn -> Đây là 2 mẫu thiết kế KHÁC NHAU HOÀN TOÀN, chỉ chấm điểm tương đồng phong cách (40 - 65 điểm), đặt is_exact_design_match = false.\n"
                "     + Nếu màu sắc hoặc kiểu dáng của trang phục phối (quần mặc kèm, chân váy, lớp lót, cổ áo) khác biệt hoàn toàn (ví dụ: ảnh khách mặc quần hồng nhạt/kem, nhưng sản phẩm ứng viên phối quần xanh lá hoặc quần đen) -> Đây không phải cùng mẫu thiết kế, chỉ chấm 40 - 65 điểm, đặt is_exact_design_match = false.\n"
                "     + Nếu sản phẩm ứng viên trùng khớp 100% cả về hoa văn thêu/đính, kiểu may, màu sắc phối và bối cảnh lookbook chính hãng -> Đây chính là mẫu thiết kế chuẩn xác 1:1, tự tin chấm 95 - 100 điểm, đặt is_exact_design_match = true.\n\n"
                "11. KẾT LUẬN CÓ CẤU TRÚC:\n"
                "   - match_level chỉ được là exact, similar hoặc different.\n"
                "   - major_mismatch = true nếu khác kiểu tay/dây, cổ áo, phom liền/set, cấu trúc corset, độ dài hoặc họa tiết chủ đạo.\n"
                "   - Nếu major_mismatch=true thì BẮT BUỘC match_level khác exact và is_exact_design_match=false.\n"
                "   - same_lookbook=true chỉ khi có bằng chứng cùng ảnh/bối cảnh/người mẫu lookbook, không suy ra chỉ từ màu và chất liệu.\n\n"
                "Hãy trả về duy nhất một chuỗi JSON theo cấu trúc sau (không kèm markdown khác):\n"
                "{\n"
                "  \"is_clothing_image\": true,\n"
                "  \"image_summary\": \"Mô tả ngắn gọn về ảnh (VD: Đầm dạ hội ren kem hoặc Áo dài thêu hoa hồng đậm)\",\n"
                "  \"reranked_products\": [\n"
                "    {\n"
                "      \"product_id\": \"MÃ_SẢN_PHẨM\",\n"
                "      \"score\": 95,\n"
                "      \"is_exact_design_match\": true,\n"
                "      \"match_level\": \"exact\",\n"
                "      \"same_garment_structure\": true,\n"
                "      \"same_lookbook\": false,\n"
                "      \"major_mismatch\": false,\n"
                "      \"matched_features\": [\"phom corset\", \"hoa ren\"],\n"
                "      \"mismatched_features\": [],\n"
                "      \"reason\": \"Lý do ngắn gọn\"\n"
                "    }\n"
                "  ]\n"
                "}"
            )

            image_part = types.Part.from_bytes(data=clean_bytes, mime_type=mime_type)
            contents = [
                types.Part.from_text(text="=== ẢNH 1: ẢNH TRANG PHỤC DO KHÁCH HÀNG TẢI LÊN ==="),
                image_part,
            ]

            # Nạp song song ảnh sản phẩm thực tế từ Rentzy CDN (tối đa 6 ảnh) để Gemini đối chiếu thị giác trực tiếp
            query_image_hash = hashlib.sha256(clean_bytes).hexdigest()
            loaded_image_ids = set()
            loaded_image_hashes: Dict[str, str] = {}
            try:
                from concurrent.futures import ThreadPoolExecutor

                def _fetch_img(idx_cand):
                    idx, c = idx_cand
                    image_candidates = list(dict.fromkeys([
                        c.get("fingerprint_image_url"),
                        c.get("primary_image_url"),
                        *(c.get("image_urls") or []),
                    ]))
                    for img_url in image_candidates:
                        if not img_url or not str(img_url).startswith("http"):
                            continue
                        try:
                            with httpx.Client(timeout=5.0) as client:
                                res = client.get(img_url)
                                if res.status_code == 200 and len(res.content) > 1000:
                                    c_mime = "image/jpeg" if img_url.lower().endswith((".jpg", ".jpeg")) else "image/png"
                                    return (idx, c, res.content, c_mime)
                        except Exception:
                            continue
                    return None

                with ThreadPoolExecutor(max_workers=6) as executor:
                    results = list(executor.map(_fetch_img, list(enumerate(candidates[:6], 1))))
                for res in results:
                    if res:
                        idx, c, data, c_mime = res
                        pid = c.get("product_id")
                        pid_key = str(pid).strip()
                        loaded_image_ids.add(pid_key)
                        loaded_image_hashes[pid_key] = hashlib.sha256(data).hexdigest()
                        c_name = c.get("name")
                        brand = c.get("brand_name") or c.get("brand") or ""
                        brand_info = f" (Thương hiệu: {brand})" if brand else ""
                        contents.append(types.Part.from_text(text=f"=== ẢNH THỰC TẾ SẢN PHẨM RENTZY #{idx} [ID: {pid}] {c_name}{brand_info} ==="))
                        contents.append(types.Part.from_bytes(data=data, mime_type=c_mime))
            except Exception as img_err:
                logger.warning("[VisualProductReranker:Warning] Lỗi khi tải song song ảnh ứng viên Rentzy: %s", img_err)

            contents.append(types.Part.from_text(text=prompt))

            config = types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.1,
                response_mime_type="application/json",
            )

            # 3. Gọi Gemini với cơ chế tự động Failover
            response = llm_service.generate_content(
                contents=contents,
                config=config,
                primary_model=settings.VISUAL_LLM_MODEL_NAME,
                fallback_models=settings.VISUAL_LLM_FALLBACK_MODELS,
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
                    pid_key = str(c.get("product_id", "")).strip()
                    c["visual_evidence_loaded"] = pid_key in loaded_image_ids
                    c["candidate_image_hash"] = loaded_image_hashes.get(pid_key)
                    c["image_bytes_exact_match"] = loaded_image_hashes.get(pid_key) == query_image_hash
                return RerankResult(candidates[:top_k], "unusable")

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
                        "is_exact_design_match": bool(item.get("is_exact_design_match", False)),
                        "match_level": str(item.get("match_level") or "").strip().lower(),
                        "same_garment_structure": item.get("same_garment_structure"),
                        "same_lookbook": bool(item.get("same_lookbook", False)),
                        "major_mismatch": bool(item.get("major_mismatch", False)),
                        "matched_features": item.get("matched_features") or [],
                        "mismatched_features": item.get("mismatched_features") or [],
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
                        "is_exact_design_match": bool(first_item.get("is_exact_design_match", False)),
                        "match_level": str(first_item.get("match_level") or "").strip().lower(),
                        "same_garment_structure": first_item.get("same_garment_structure"),
                        "same_lookbook": bool(first_item.get("same_lookbook", False)),
                        "major_mismatch": bool(first_item.get("major_mismatch", False)),
                        "matched_features": first_item.get("matched_features") or [],
                        "mismatched_features": first_item.get("mismatched_features") or [],
                        "rerank_reason": first_item.get("reason", "Mẫu thiết kế tương đồng"),
                    }

            for rank_info in score_map.values():
                exact = bool(rank_info.get("is_exact_design_match"))
                match_level = str(rank_info.get("match_level") or ("exact" if exact else "similar"))
                major_mismatch = bool(rank_info.get("major_mismatch"))
                structure = rank_info.get("same_garment_structure")
                if major_mismatch or match_level != "exact" or structure is False:
                    rank_info["is_exact_design_match"] = False
                if major_mismatch:
                    rank_info["match_level"] = "different"
                    rank_info["rerank_score"] = min(float(rank_info["rerank_score"]), 0.79)
                else:
                    rank_info["match_level"] = match_level

            # A high text-only score is not visual proof. If the candidate CDN
            # image was unavailable, cap confidence and force a non-exact result.
            for pid_str, rank_info in score_map.items():
                if pid_str not in loaded_image_ids:
                    rank_info["rerank_score"] = min(float(rank_info["rerank_score"]), 0.55)
                    rank_info["is_exact_design_match"] = False
                    rank_info["rerank_reason"] = (
                        f"{rank_info.get('rerank_reason', '')} "
                        "(Chưa tải được ảnh ứng viên để xác minh trực quan.)"
                    ).strip()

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
                    prod["is_exact_design_match"] = rank_info.get("is_exact_design_match", False)
                    prod["match_level"] = rank_info.get("match_level", "similar")
                    prod["same_garment_structure"] = rank_info.get("same_garment_structure")
                    prod["same_lookbook"] = rank_info.get("same_lookbook", False)
                    prod["major_mismatch"] = rank_info.get("major_mismatch", False)
                    prod["matched_features"] = rank_info.get("matched_features", [])
                    prod["mismatched_features"] = rank_info.get("mismatched_features", [])
                    prod["is_clothing_image"] = is_clothing_image
                    prod["image_summary"] = image_summary
                    prod["visual_evidence_loaded"] = pid_str in loaded_image_ids
                    prod["candidate_image_hash"] = loaded_image_hashes.get(pid_str)
                    prod["image_bytes_exact_match"] = loaded_image_hashes.get(pid_str) == query_image_hash
                    reranked_list.append(prod)

            # Các sản phẩm không được LLM xếp hạng (nếu có) sẽ đưa về cuối
            for rem_prod in candidate_dict.values():
                rem_prod["original_cosine_score"] = rem_prod.get("similarity_score", 0.0)
                rem_prod["is_exact_design_match"] = False
                rem_prod["is_clothing_image"] = is_clothing_image
                rem_prod["image_summary"] = image_summary
                rem_pid = str(rem_prod.get("product_id", "")).strip()
                rem_prod["visual_evidence_loaded"] = rem_pid in loaded_image_ids
                rem_prod["candidate_image_hash"] = loaded_image_hashes.get(rem_pid)
                rem_prod["image_bytes_exact_match"] = loaded_image_hashes.get(rem_pid) == query_image_hash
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

            if not final_top or final_top[0].get("rerank_score") is None:
                logger.warning("  └── [VisualSearch:Reranker:Unusable] Ứng viên đầu chưa được model chấm điểm")
                return RerankResult(candidates[:top_k], "unusable")
            return RerankResult(final_top, "verified")

        except json.JSONDecodeError as exc:
            logger.warning("  └── [VisualSearch:Reranker:Unusable] JSON không hợp lệ: %s", exc)
            return RerankResult(candidates[:top_k], "unusable")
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
            return RerankResult(candidates[:top_k], "unavailable")


visual_product_reranker = VisualProductReranker()
