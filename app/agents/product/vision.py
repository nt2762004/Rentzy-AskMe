"""
Product Vision Analyzer Service for Rentzy.
Sử dụng Gemini Multimodal để quan sát và phân tích chi tiết ảnh trang phục người dùng tải lên:
- Xác định ảnh có phải là trang phục thời trang hay không (phân loại ảnh ngoại lai / screenshot).
- Trích xuất thông tin chuyên môn của Stylist: Phom dáng, màu sắc, chất liệu, chi tiết may đo, hoàn cảnh.
- Trả về bản mô tả chi tiết được định dạng trực quan (Visual Hierarchy) để kiểm thử mức độ hiểu ảnh của AI.
"""

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional
from google.genai import types

from app.services.llm import llm_service
from app.services.embedder import validate_and_process_image
from app.services.fashion_search import fashion_search_service
from app.services.rentzy_catalog import rentzy_catalog_service
from app.services.reverse_image import (
    reverse_search_service,
    is_invalid_brand_name,
    is_invalid_model_name,
)
from app.agents.product.prompts import (
    FASHION_VISION_SYSTEM_INSTRUCTION,
    build_fashion_vision_prompt,
)

logger = logging.getLogger(__name__)


class ProductVisionAnalyzer:
    """Service phân tích hình ảnh trang phục bằng Gemini Vision cho Product Agent."""

    def __init__(self):
        pass

    def analyze_image(
        self,
        image_bytes: bytes,
        user_message: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Phân tích hình ảnh do người dùng gửi:
        1. Xác thực và tiền xử lý bytes ảnh (JPEG/PNG/WEBP, kích thước tối ưu).
        2. Gửi ảnh + prompt Stylist tới Gemini Vision qua LLMService.
        3. Parse JSON trích xuất đặc trưng thời trang hoặc lý do ảnh ngoại lai.
        4. Định dạng câu trả lời theo chuẩn Visual Hierarchy 3 cấp độ.
        """
        t0 = time.perf_counter()

        # 1. Xác thực và chuẩn hóa ảnh
        clean_bytes, mime_type = validate_and_process_image(image_bytes)

        # 2. Tìm kiếm ảnh ngược qua Google Lens (SerpApi) nếu đã cấu hình API key
        lens_data = reverse_search_service.search_by_image(clean_bytes)
        raw_lens_brand = lens_data.get("brand") if lens_data else None
        is_in_rentzy = lens_data.get("is_in_rentzy", False) if lens_data else False
        # Tiền kiểm định: đảm bảo lens_brand không phải là tên báo chí/sàn TMĐT
        lens_brand = raw_lens_brand if raw_lens_brand and not is_invalid_brand_name(raw_lens_brand) else None
        lens_model = lens_data.get("model_name") if lens_data else None
        lens_articles = lens_data.get("articles") if lens_data else []

        # 3. Tạo nội dung gửi Gemini Vision kèm thông tin đối chiếu thực tế từ Google Lens
        image_part = types.Part.from_bytes(data=clean_bytes, mime_type=mime_type)
        user_context = user_message or ""
        top_matches = lens_data.get("top_matches") if lens_data else []
        lens_titles = lens_data.get("raw_titles") if lens_data else []
        if lens_brand or lens_model or top_matches or lens_titles:
            rentzy_status = "ĐỐI TÁC CHÍNH HÃNG RENTZY" if is_in_rentzy else "MẪU NGOÀI HỆ THỐNG RENTZY"
            user_context += (
                f"\n[Dữ liệu đối chiếu từ Hệ thống Thời trang Rentzy & Google Lens]:\n"
                f"- Tình trạng hệ thống Rentzy: {rentzy_status}\n"
                f"- Gợi ý sơ bộ: Thương hiệu/Nhà thiết kế: {lens_brand or 'Chưa rõ'}, Tên mẫu/BST: {lens_model or 'Chưa rõ'}.\n"
                f"- Các kết quả tìm kiếm thực tế trên web (Top Matches từ Rentzy & Nền tảng thời trang VN):\n"
            )
            if top_matches:
                for idx, tm in enumerate(top_matches[:6], 1):
                    user_context += f"  {idx}. Tiêu đề: \"{tm['title']}\" | Nguồn: {tm['source']} | Link: {tm['link']}\n"
            elif lens_titles:
                for idx, t in enumerate(lens_titles[:6], 1):
                    user_context += f"  {idx}. {t}\n"
            user_context += (
                "\n*CHỈ DẪN QUAN TRỌNG VỀ ĐỊNH VỊ THƯƠNG HIỆU RENTZY*:\n"
                "- Đây là Chatbot phục vụ riêng cho Rentzy. Ưu tiên cao nhất là nhận diện và đối chiếu với các Thương hiệu đối tác của Rentzy.\n"
                "- TUYỆT ĐỐI KHÔNG nhận các shop bán lẻ quốc tế (Show Me Your Mumu, Shein, Peppermayo, Bloomingdale's, Emprada...) làm thương hiệu.\n"
                "- Nếu trang phục thuộc thương hiệu đối tác Rentzy (ví dụ: AEVA Atelier, Cindy C, 21SIX...), ghi nhận chính xác tên thương hiệu đó.\n"
                "- Nếu trang phục thuộc studio ngoài (ví dụ: LEI STUDIO) hoặc chưa rõ, ghi nhận trung thực và không gán nhầm brand quốc tế.\n"
                "- TUYỆT ĐỐI KHÔNG lấy các cụm từ tiếp thị / giật tít mạng xã hội (như 'Hàng mới về', 'Thuê đầm Rentzy', 'New Arrival'...) làm tên mẫu thiết kế.\n"
                "- Trích xuất tên mẫu thiết kế cụ thể và đầy đủ từ tiêu đề hoặc đường dẫn khớp nhất (ví dụ: 'Sirius Dress', 'Matilda Corset Set', 'Aurelian Boat Neck Set').\n"
            )
        prompt_text = build_fashion_vision_prompt(user_context)
        contents = [image_part, prompt_text]

        config = types.GenerateContentConfig(
            system_instruction=FASHION_VISION_SYSTEM_INSTRUCTION,
            temperature=0.1,
        )

        logger.info(
            "  ├── [ProductVision:Analyze] Bắt đầu gọi Gemini Vision (Mime: %s, Size: %d KB)...",
            mime_type,
            len(clean_bytes) // 1024,
        )

        # 4. Thực thi gọi Gemini qua llm_service
        t_llm_start = time.perf_counter()
        try:
            response = llm_service.generate_content(contents=contents, config=config)
            raw_text = response.text.strip() if response and response.text else "{}"
        except Exception as exc:
            logger.error("  └── [ProductVision:Error] Gọi Gemini Vision thất bại: %s", exc)
            return self._build_fallback_response("Không thể kết nối đến mô hình thị giác AI.")

        t_elapsed = (time.perf_counter() - t_llm_start) * 1000
        logger.info("  ├── [ProductVision:Done] Gemini Vision phản hồi thành công trong %.1fms", t_elapsed)

        # 5. Trích xuất JSON từ phản hồi của model
        analysis_data = self._parse_json_response(raw_text)
        is_fashion = bool(analysis_data.get("is_fashion_image", True))

        grounded_rentzy: Optional[Dict[str, Any]] = None

        if is_fashion:
            # 5.0 Tiền xử lý kết hợp thực thể thực tế từ Google Lens vào analysis_data trước khi Grounding
            current_model = analysis_data.get("model_name")
            if lens_model and not is_invalid_model_name(lens_model):
                if (
                    not current_model
                    or is_invalid_model_name(current_model)
                    or any(g in current_model.lower() for g in ["đầm", "váy", "áo", "set", "trang phục", "chưa rõ", "dạ hội", "dự tiệc"])
                    or len(lens_model.split()) > len(current_model.split())
                ):
                    analysis_data["model_name"] = lens_model

            current_brand = analysis_data.get("brand_or_designer")
            if lens_brand and not is_invalid_brand_name(lens_brand):
                if not current_brand or is_invalid_brand_name(current_brand) or any(g in current_brand.lower() for g in ["chưa", "may đo", "unknown"]):
                    analysis_data["brand_or_designer"] = lens_brand

            # Gắn cờ is_in_rentzy sơ bộ từ Google Lens
            analysis_data["is_in_rentzy"] = is_in_rentzy

            # 5.1 Ưu tiên cao nhất: Đối chiếu trực tiếp với kho sản phẩm thực tế của Rentzy
            grounded_rentzy = rentzy_catalog_service.ground_product(
                analysis_data=analysis_data,
                image_bytes=clean_bytes,
                user_message=user_message,
            )

            if grounded_rentzy:
                logger.info(
                    "  ├── [ProductVision:Grounding] Đã đối chiếu chính xác sản phẩm Rentzy: [%s] %s | Brand: %s (Confidence: %s)",
                    grounded_rentzy.get("product_id"),
                    grounded_rentzy.get("name"),
                    grounded_rentzy.get("brand"),
                    grounded_rentzy.get("confidence_score"),
                )
                analysis_data["brand_or_designer"] = grounded_rentzy["brand"]
                analysis_data["model_name"] = grounded_rentzy["name"]
                analysis_data["is_in_rentzy"] = True
                analysis_data["rentzy_product"] = grounded_rentzy
                if grounded_rentzy.get("rental_price"):
                    analysis_data["estimated_price"] = f"{grounded_rentzy['rental_price']:,}đ (Giá thuê Rentzy)"
            else:
                # 5.2 Fallback: Sử dụng dữ liệu đối chiếu từ Google Lens nếu không có trên kho Rentzy
                if is_invalid_brand_name(analysis_data.get("brand_or_designer")):
                    analysis_data["brand_or_designer"] = lens_brand or "Thiết kế may đo / Brand chưa công bố"

                if lens_brand and (not analysis_data.get("brand_or_designer") or "chưa" in analysis_data.get("brand_or_designer", "").lower() or "may đo" in analysis_data.get("brand_or_designer", "").lower()):
                    analysis_data["brand_or_designer"] = lens_brand

                # Hậu kiểm tên mẫu thiết kế: chống giật tít, rác tiếp thị hoặc tên chung chung
                c_model = analysis_data.get("model_name")
                if is_invalid_model_name(c_model):
                    if lens_model and not is_invalid_model_name(lens_model):
                        analysis_data["model_name"] = lens_model
                    else:
                        cat = analysis_data.get("category") or "Trang phục"
                        color = analysis_data.get("main_color") or ""
                        analysis_data["model_name"] = f"{cat} {color} thiết kế".strip()
                elif lens_model and not is_invalid_model_name(lens_model) and (
                    not c_model
                    or c_model in ["Đầm", "Váy", "Đầm dạ hội", "Chưa rõ", "Trang phục dạ hội / dự tiệc", "Đầm tiệc"]
                    or "chưa" in c_model.lower()
                ):
                    analysis_data["model_name"] = lens_model

        # 6. Tra cứu bài viết, tin tức thời trang liên quan (kèm liên kết sản phẩm chính thức Rentzy)
        articles = []
        if is_fashion:
            if grounded_rentzy and grounded_rentzy.get("detail_url"):
                price_txt = f"{grounded_rentzy['rental_price']:,}đ" if grounded_rentzy.get("rental_price") else "Liên hệ"
                articles.append({
                    "title": f"Mẫu {grounded_rentzy['name']} tại Tủ đồ Rentzy",
                    "url": grounded_rentzy["detail_url"],
                    "snippet": f"Thương hiệu: {grounded_rentzy['brand']} | Giá thuê chính hãng: {price_txt}",
                })

            if lens_articles:
                # Đã có danh sách link chính xác từ Google Lens
                articles.extend([a for a in lens_articles if "ciel" not in a.get("url", "").lower()][:2])
            else:
                # Fallback tra cứu qua DuckDuckGo HTML Search
                keywords = analysis_data.get("search_keywords") or []
                brand = analysis_data.get("brand_or_designer")
                model_name = analysis_data.get("model_name")
                try:
                    searched_articles = fashion_search_service.search_fashion_articles(
                        keywords=keywords,
                        brand=brand,
                        model_name=model_name,
                        max_results=2,
                    )
                    articles.extend(searched_articles)
                except Exception as e:
                    logger.warning("  └── [ProductVision:Warning] Tra cứu bài viết thất bại: %s", e)

        # 7. Định dạng văn bản trả về người dùng (Visual Hierarchy)
        reply_message = self.format_analysis_reply(analysis_data, articles=articles)

        return {
            "is_fashion_image": is_fashion,
            "analysis": analysis_data,
            "articles": articles,
            "reply_message": reply_message,
            "suggested_options": None,
        }

    def _parse_json_response(self, raw_text: str) -> Dict[str, Any]:
        """Trích xuất và parse an toàn chuỗi JSON từ phản hồi raw của LLM."""
        try:
            return json.loads(raw_text)
        except Exception:
            pass

        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw_text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except Exception:
                pass

        match_bracket = re.search(r"(\{.*\})", raw_text, re.DOTALL)
        if match_bracket:
            try:
                return json.loads(match_bracket.group(1))
            except Exception:
                pass

        logger.warning("  └── [ProductVision:Warning] Không parse được JSON, sử dụng dữ liệu mặc định")
        return {
            "is_fashion_image": True,
            "brand_or_designer": "Thiết kế may đo / Brand chưa công bố",
            "model_name": "Đầm dạ hội dự tiệc",
            "estimated_price": "Khoảng 1.500.000đ - 3.000.000đ",
            "celeb_context": "Xu hướng thời trang dạ hội & tiệc cưới",
            "search_keywords": ["đầm dạ hội thiết kế", "váy dự tiệc sang trọng"],
            "category": "Trang phục dạ hội / dự tiệc",
            "silhouette": "Thiết kế cao cấp",
            "main_color": "Tiêu chuẩn",
            "material": "Chất liệu cao cấp",
            "standout_details": ["Đường may tinh tế"],
            "suitable_occasions": ["Dự tiệc, sự kiện"],
            "stylist_evaluation": raw_text[:300] if raw_text else "Thiết kế nổi bật và thanh lịch.",
            "rentzy_compatibility": "Phù hợp với phong cách dự tiệc của Rentzy.",
        }

    def format_analysis_reply(
        self,
        analysis: Dict[str, Any],
        articles: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        """Định dạng bản mô tả hình ảnh theo chuẩn Google Lens Fashion Mode & Stylist."""
        is_fashion = bool(analysis.get("is_fashion_image", True))

        if not is_fashion:
            desc = analysis.get("non_fashion_description") or "hình ảnh không phải trang phục"
            return (
                f"Dạ Nàng ơi! Rentzy nhận thấy bức ảnh Nàng vừa gửi là **{desc}** chứ không chứa mẫu trang phục thời trang cụ thể ạ.\n\n"
                "1. **Gợi ý từ Rentzy:**\n"
                "   - Nàng vui lòng gửi một bức ảnh rõ nét chụp mẫu váy đầm hoặc trang phục Nàng đang yêu thích nhé.\n"
                "   - Nàng cũng có thể miêu tả trực tiếp bằng tin nhắn (ví dụ: *\"tìm đầm dạ hội màu đỏ cúp ngực\"*), Rentzy sẽ gợi ý ngay ạ!\n\n"
                "Lưu ý: Tủ đồ Rentzy chuyên về các dòng đầm dạ hội, váy đi tiệc cưới, sự kiện và áo dài thiết kế."
            )

        raw_brand = analysis.get("brand_or_designer")
        brand = "Thiết kế may đo / Brand chưa công bố" if not raw_brand or is_invalid_brand_name(raw_brand) else raw_brand
        model_name = analysis.get("model_name") or "Trang phục dạ hội / dự tiệc"
        price = analysis.get("estimated_price") or "Đang cập nhật"
        celeb_context = analysis.get("celeb_context") or "Xu hướng thời trang tiệc cưới & sự kiện"

        cat = analysis.get("category") or "Trang phục thiết kế"
        silhouette = analysis.get("silhouette") or "Thiết kế tôn dáng thanh lịch"
        color = analysis.get("main_color") or "Tiêu chuẩn"
        material = analysis.get("material") or "Chất liệu cao cấp"

        details = analysis.get("standout_details") or []
        if isinstance(details, list) and details:
            details_str = ", ".join(details)
        else:
            details_str = str(details) if details else "Đường may tỉ mỉ, phom dáng chuẩn"

        occasions = analysis.get("suitable_occasions") or []
        if isinstance(occasions, list) and occasions:
            occasions_str = ", ".join(occasions)
        else:
            occasions_str = str(occasions) if occasions else "Dự tiệc cưới, sự kiện sang trọng"

        stylist_eval = analysis.get("stylist_evaluation") or "Mẫu thiết kế mang phong cách thanh lịch, quyến rũ và tôn vinh vóc dáng người mặc."
        rentzy_compat = analysis.get("rentzy_compatibility") or "Thiết kế rất hài hòa với phong cách tủ đồ dự tiệc của Rentzy."

        # Tổng hợp đặc trưng thiết kế gọn gàng
        shape = silhouette if silhouette and silhouette != "Thiết kế tôn dáng thanh lịch" else cat
        feature_desc = f"{shape}, chất liệu {material}"
        if details_str and details_str != "Đường may tỉ mỉ, phom dáng chuẩn":
            feature_desc += f"; điểm nhấn {details_str}"
        if color and color != "Tiêu chuẩn":
            feature_desc += f" (Màu {color})"

        brand_line = f"• **Thương hiệu:** {brand}"
        if analysis.get("is_in_rentzy"):
            brand_line += " (Đối tác chính hãng Rentzy)"
        elif brand and "chưa" not in brand.lower() and "may đo" not in brand.lower():
            brand_line += " (Mẫu ngoài hệ sinh thái Rentzy)"

        lines = [
            "Dạ Rentzy đã nhận diện trang phục trong ảnh của Nàng:\n",
            brand_line,
            f"• **Mẫu thiết kế / BST:** {model_name}",
            f"• **Đặc trưng:** {feature_desc}",
        ]

        rentzy_prod = analysis.get("rentzy_product")
        if rentzy_prod and rentzy_prod.get("rental_price"):
            lines.append(f"• **Tủ đồ Rentzy:** Có sẵn mẫu này (Giá thuê từ {rentzy_prod['rental_price']:,}đ)")
        else:
            lines.append("• **Tủ đồ Rentzy:** Mẫu thiết kế này hiện tạm chưa có sẵn trong tủ đồ Rentzy ạ.")

        return "\n".join(lines)

    def _build_fallback_response(self, error_msg: str) -> Dict[str, Any]:
        """Tạo câu trả lời fallback khi gặp lỗi bất khả kháng."""
        return {
            "is_fashion_image": True,
            "analysis": {},
            "reply_message": (
                "Dạ Rentzy đã nhận được hình ảnh của Nàng nhưng tạm thời hệ thống phân tích thị giác đang bận. "
                "Nàng có thể thử gửi lại ảnh sau giây lát hoặc miêu tả thêm kiểu dáng bằng tin nhắn để Rentzy hỗ trợ Nàng nhé!"
            ),
            "suggested_options": None,
        }


product_vision_analyzer = ProductVisionAnalyzer()
# Backward compatible alias for existing imports
CatalogVisionAnalyzer = ProductVisionAnalyzer
catalog_vision_analyzer = product_vision_analyzer
