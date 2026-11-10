import json
import logging
import warnings
warnings.filterwarnings("ignore")

from typing import Dict, Any, List, Optional
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from app.core.config import settings
from app.core.intents import INTENT_CATALOG, IntentEnum
from app.services.llm import llm_service

logger = logging.getLogger(__name__)

class IntentClassificationResult(BaseModel):
    intent: str = Field(..., description="Mã Intent chuẩn (1 trong 5 mã: overview, product, booking, support, fallback)")
    secondary_intents: List[str] = Field(default_factory=list, description="Danh sách các Intent phụ nếu câu hỏi có nhiều ý định rõ ràng")
    is_compound: bool = Field(default=False, description="True nếu câu hỏi hỏi từ 2 ý định trở lên một cách rõ ràng")
    confidence: float = Field(..., description="Độ tin cậy từ 0.00 đến 1.00")
    need_clarification: bool = Field(default=False, description="CHỈ True nếu câu hỏi quá ngắn, tối nghĩa hoặc thiếu thông tin trầm trọng")
    suggested_options: Optional[List[str]] = Field(default=None, description="Danh sách các lựa chọn làm rõ")
    intent_detail: Optional[str] = Field(default=None, description="Tác vụ chi tiết trong domain đã phân loại")
    reasoning: Optional[str] = Field(default=None, description="Giải thích lý do nhận diện")

class IntentClassifierService:
    def __init__(self):
        self._client: Optional[genai.Client] = None
        if settings.GEMINI_API_KEY:
            self._client = genai.Client(api_key=settings.GEMINI_API_KEY)

    def classify(self, message: str, chat_history: Optional[List[Dict[str, str]]] = None) -> IntentClassificationResult:
        """
        Phân loại câu hỏi của người dùng vào 1 trong 5 Intent cấp 1 bằng Google Gemini Flash Lite.
        Hỗ trợ nhận diện từ viết tắt, lỗi chính tả, mơ hồ và multi-intent (câu hỏi phức hợp).
        """
        # 1. Rule-based heuristic check trước cho câu từ ngắn/rõ ràng
        normalized_msg = message.strip().lower()
        
        # Check câu chào hỏi đơn giản
        from app.core.greetings import is_simple_greeting
        if is_simple_greeting(normalized_msg):
            return IntentClassificationResult(
                intent=IntentEnum.OVERVIEW.value,
                confidence=1.0,
                reasoning="Rule-based fast match for simple greeting"
            )

        # Check liên hệ CSKH / Hotline / Gặp người thật
        if any(kw in normalized_msg for kw in ["gặp nhân viên", "nói chuyện người thật", "gặp tư vấn", "gọi hotline", "cho xin số cskh", "nhân viên tư vấn", "tư vấn viên", "chuyên viên tư vấn", "chat với sale"]):
            return IntentClassificationResult(
                intent=IntentEnum.SUPPORT.value,
                confidence=0.98,
                reasoning="Rule-based keyword match for Support"
            )

        # Check Booking đặt giữ đồ hoặc Đăng ký gói Membership
        if any(kw in normalized_msg for kw in ["đặt lịch thuê", "book đồ", "booking", "đặt váy này", "đặt mẫu này", "thuê chiếc này"]):
            return IntentClassificationResult(
                intent=IntentEnum.BOOKING.value,
                confidence=0.98,
                reasoning="Rule-based keyword match for Booking"
            )

        if any(kw in normalized_msg for kw in ["gói thành viên", "membership", "member-ship", "hội viên", "rentzy.vn/member-ship"]):
            if any(kw in normalized_msg for kw in ["đăng ký", "mua gói", "kích hoạt", "tham gia"]):
                return IntentClassificationResult(
                    intent=IntentEnum.BOOKING.value,
                    confidence=0.98,
                    reasoning="Rule-based keyword match for Membership Enrollment"
                )
            return IntentClassificationResult(
                intent=IntentEnum.OVERVIEW.value,
                confidence=0.98,
                reasoning="Rule-based keyword match for Membership Info (Overview)"
            )

        # Check Hàng nhập mới từ hãng hoặc chính sách cọc/thuê
        if any(kw in normalized_msg for kw in ["hàng nhập mới", "nhập mới", "gửi từ hãng", "hãng gửi", "đồ nhập mới"]):
            return IntentClassificationResult(
                intent=IntentEnum.OVERVIEW.value,
                confidence=0.98,
                reasoning="Rule-based keyword match for Brand Import Policy (Overview)"
            )

        # Check câu hỏi truy hồi lịch sử trò chuyện / hỏi tiếp nối (Conversation Recall)
        history_recall_patterns = [
            "tôi vừa hỏi gì", "tôi vừa gửi gì", "tôi vừa nhắn gì", "tôi vừa tra gì",
            "tôi vừa nói gì", "vừa nãy tôi hỏi gì", "lúc nãy tôi hỏi gì", "vừa nãy hỏi gì",
            "lúc nãy hỏi gì", "lúc nãy mình nói về cái gì", "mình vừa nói gì",
            "mình vừa trao đổi gì", "nhắc lại câu trước", "vừa hỏi gì thế", "vừa gửi gì vậy",
            "tôi vừa tìm gì", "mình vừa tìm gì", "vừa hỏi gì",
            "vừa hỏi về", "bộ váy nào", "váy nào", "mẫu nào", "đầm nào", "chiếc nào",
            "trước đó nữa", "trước đó", "trước nữa", "bộ trước", "váy trước", "ảnh trước",
            "chiếc trước", "mẫu trước", "câu trước", "lần trước", "váy đầu tiên", "bộ đầu tiên"
        ]
        if any(kw in normalized_msg for kw in history_recall_patterns) and chat_history:
            has_product_history = False
            for m in reversed(chat_history):
                content = m.get("content", "").lower()
                if any(k in content for k in [
                    "nhận diện trang phục", "thương hiệu:", "mẫu thiết kế",
                    "[đã gửi một hình ảnh trang phục]", "váy", "đầm", "áo dài", "giá thuê", "google lens"
                ]):
                    has_product_history = True
                    break

            target_intent = IntentEnum.PRODUCT.value if has_product_history else IntentEnum.OVERVIEW.value
            return IntentClassificationResult(
                intent=target_intent,
                confidence=0.98,
                need_clarification=False,
                reasoning=f"Rule-based match for history recall query retaining ongoing {target_intent} context"
            )

        # 2. Tạo prompt hệ thống với danh mục 5 Intent cấp 1
        intent_descriptions = "\n".join([
            f"- `{code}` ({info['title']}): {info['description']} (Từ khóa tiêu biểu: {', '.join(info['keywords'][:5])})"
            for code, info in INTENT_CATALOG.items()
        ])

        system_instruction = f"""Bạn là Bộ phân loại Ý định (Intent Classifier Engine) cho Chatbot của thương hiệu thời trang Rentzy.
Nhiệm vụ của bạn là phân tích câu hỏi tự nhiên của khách hàng (có thể chứa từ viết tắt như 'cọc', 'tly', 'sm', 'pky', lỗi chính tả) và xếp vào đúng các Intent phù hợp:

{intent_descriptions}

Quy tắc phân loại TOÀN CỤC:
1. Từ viết tắt & Thuật ngữ thời trang: Hiểu đúng 'cọc' = đặt cọc, 'tly' = thanh lý, 'sm' = showroom, 'pky' = phụ kiện.
2. PHÂN BIỆT RẠCH RÒI: CÂU HỎI KÉP / PHỨC HỢP (COMPOUND QUERY) vs CÂU HỎI MƠ HỒ (AMBIGUOUS):
   - CÂU HỎI KÉP / PHỨC HỢP (`is_compound = true`):
     Khi khách hàng hỏi rõ ràng từ 2 nội dung trở lên trong cùng một câu (Ví dụ:
       * 'Chính sách đặt cọc và bảng giá thuê đồ tại Rentzy như thế nào?'
       * 'Showroom ở đâu và mở cửa mấy giờ, có cho thử đồ không?'
       * 'Bao lâu thì hoàn tiền cọc và trả đồ có cần giặt không?'
       * 'Mô hình Rentzy hoạt động thế nào và các gói thành viên có ưu đãi gì?'
     )
     => Xếp ý định chính vào `intent`, danh sách các ý định còn lại vào `secondary_intents`, đặt `is_compound = true`.
     => BẮT BUỘC ĐẶT `need_clarification = false` (Vì khách đã hỏi rất rõ ràng từng ý, bot sẽ trả lời gộp cả các ý, TUYỆT ĐỐI KHÔNG bắt khách chọn lại).

   - CÂU HỎI MƠ HỒ THỰC SỰ (`need_clarification = true`):
     CHỈ KHI câu hỏi quá ngắn, thiếu chủ vị ngữ, cụt lủn không rõ ngữ cảnh (Ví dụ: 'giá', 'thuê', 'tư vấn', 'chính sách') hoặc phân vân giữa 2 nghiệp vụ hoàn toàn khác nhau (Ví dụ: 'tôi nên mua thanh lý hay thuê').
     => Đặt `need_clarification = true`, `is_compound = false`, và cung cấp `suggested_options` để khách chọn.

3. CÂU HỎI TRUY HỒI LỊCH SỬ / HỎI TIẾP NỐI:
   - Nếu khách hàng hỏi lại nội dung vừa trao đổi hoặc vừa gửi ở các lượt trước (ví dụ: 'tôi vừa hỏi gì', 'tôi vừa gửi gì', 'tôi vừa tra gì', 'lúc nãy mình nói về cái gì', 'mẫu này giá bao nhiêu', 'nó có size M không'):
   - HÃY GIỮ NGUYÊN Intent của chủ đề đang được thảo luận ở các lượt gần nhất trong [Ngữ cảnh hội thoại gần đây].
   - Đặt `need_clarification = false`.
   - TUYỆT ĐỐI KHÔNG xếp các câu hỏi truy hồi lịch sử này vào 'support' hoặc 'fallback'.

4. HƯỚNG DẪN TÌM BẰNG HÌNH ẢNH:
   - Nếu khách muốn tìm sản phẩm bằng ảnh, hỏi cách gửi ảnh, tra cứu từ ảnh hoặc muốn tải ảnh lên nhưng CHƯA gửi ảnh, xếp `intent = "product"` và `intent_detail = "visual_search_guidance"`.
   - Không biến yêu cầu này thành luồng chọn loại váy, phong cách hoặc ngân sách.
   - Với các yêu cầu khác, đặt `intent_detail = null`.

5. Tính toán `confidence` từ 0.00 đến 1.00. Nếu không liên quan đến Rentzy hoặc thời trang (VD: thời tiết, toán học), xếp vào `fallback` với confidence = 1.00.

BẮT BUỘC TRẢ VỀ DẠNG JSON SCHEMA CHÍNH XÁC:
{{
  "intent": "mã_intent_chính",
  "secondary_intents": ["mã_intent_phụ_1"],
  "is_compound": true,
  "confidence": 0.95,
  "need_clarification": false,
  "suggested_options": null,
  "intent_detail": "visual_search_guidance hoặc null",
  "reasoning": "Lý do phân loại"
}}
"""

        prompt = f"Câu hỏi của khách hàng: \"{message}\""
        if chat_history and len(chat_history) > 0:
            history_str = "\n".join([f"{msg.get('role', 'user')}: {msg.get('content', '')}" for msg in chat_history[-20:]])
            prompt = f"Ngữ cảnh hội thoại trong phiên:\n{history_str}\n\n{prompt}"

        try:
            response = llm_service.generate_content(
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    temperature=0.1
                )
            )

            result_dict = json.loads(response.text)
            intent_code = result_dict.get("intent", IntentEnum.FALLBACK.value)
            if intent_code not in INTENT_CATALOG:
                intent_code = IntentEnum.FALLBACK.value

            secondary_raw = result_dict.get("secondary_intents") or []
            secondary_intents = [it for it in secondary_raw if it in INTENT_CATALOG and it != intent_code]
            is_compound = bool(result_dict.get("is_compound", False)) or len(secondary_intents) > 0

            # Nếu là câu hỏi phức hợp đã có các intent rõ ràng, cấm need_clarification
            need_clarification = bool(result_dict.get("need_clarification", False))
            if is_compound:
                need_clarification = False

            return IntentClassificationResult(
                intent=intent_code,
                secondary_intents=secondary_intents,
                is_compound=is_compound,
                confidence=float(result_dict.get("confidence", 0.85)),
                need_clarification=need_clarification,
                suggested_options=result_dict.get("suggested_options") if need_clarification else None,
                intent_detail=(
                    "visual_search_guidance"
                    if intent_code == IntentEnum.PRODUCT.value
                    and result_dict.get("intent_detail") == "visual_search_guidance"
                    else None
                ),
                reasoning=result_dict.get("reasoning")
            )

        except Exception as e:
            logger.error(f"Lỗi khi gọi Gemini Intent Classifier ({e}). Fallback về Heuristic matching!")
            # Fallback heuristic: chọn intent có từ khóa khớp đặc thù nhất
            matched_intents = []
            for code, info in INTENT_CATALOG.items():
                matched_kws = [kw for kw in info.get("keywords", []) if kw in normalized_msg]
                if matched_kws:
                    score = sum(len(kw) for kw in matched_kws)
                    matched_intents.append((code, score))

            if matched_intents:
                matched_intents.sort(key=lambda x: x[1], reverse=True)
                best_intent = matched_intents[0][0]
                secondary = [it[0] for it in matched_intents[1:] if it[1] >= 4]
                is_comp = len(secondary) > 0
                return IntentClassificationResult(
                    intent=best_intent,
                    secondary_intents=secondary,
                    is_compound=is_comp,
                    confidence=0.75,
                    need_clarification=False,
                    reasoning="Fallback keyword match"
                )

            return IntentClassificationResult(
                intent=IntentEnum.FALLBACK.value,
                confidence=0.50,
                reasoning="Fallback default out of scope"
            )

intent_classifier = IntentClassifierService()
