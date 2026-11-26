"""Write one conversational answer from facts selected by backend agents."""

from __future__ import annotations

import json
import logging
from typing import Any, Mapping, Sequence

from google.genai import types

from app.services.agent_instructions import (
    BOOKING_SYSTEM_INSTRUCTION,
    GENERAL_SYSTEM_INSTRUCTION,
    OVERVIEW_SYSTEM_INSTRUCTION,
    PRODUCT_SYSTEM_INSTRUCTION,
    SUPPORT_SYSTEM_INSTRUCTION,
)
from app.services.llm import llm_service
from app.services.llm_prompt import redact_profile_values

logger = logging.getLogger(__name__)

_INSTRUCTIONS = {
    "product": PRODUCT_SYSTEM_INSTRUCTION,
    "overview": OVERVIEW_SYSTEM_INSTRUCTION,
    "support": SUPPORT_SYSTEM_INSTRUCTION,
    "booking": BOOKING_SYSTEM_INSTRUCTION,
    "general": GENERAL_SYSTEM_INSTRUCTION,
}
_UNAVAILABLE_REPLY = "Dạ mình chưa thể trả lời lúc này. Nàng thử lại giúp mình nhé."


def _safe_data(value: Any, profile: Mapping[str, Any] | None) -> Any:
    """Remove customer identifiers before sending backend evidence to the model."""
    if isinstance(value, Mapping):
        return {
            str(key): _safe_data(item, profile)
            for key, item in value.items()
            if str(key).lower() not in {"phone", "email", "full_name", "customer_name", "address", "image_bytes"}
        }
    if isinstance(value, (list, tuple)):
        return [_safe_data(item, profile) for item in value]
    if isinstance(value, str):
        return redact_profile_values(value, profile)
    return value if value is None or isinstance(value, (bool, int, float)) else str(value)


def _unavailable_reply(evidence: Sequence[Mapping[str, Any]]) -> str:
    """Preserve backend action status if the model service is unavailable."""
    for item in evidence:
        if item.get("kind") != "action_result" or item.get("action_name") not in {
            "request_consultation", "offer_visual_contact",
        }:
            continue
        if item.get("status") == "requires_information" or item.get("data", {}).get("offer_contact"):
            return "Dạ, Nàng để lại số điện thoại trong biểu mẫu để Rentzy liên hệ tư vấn nhé ạ."
        if item.get("status") == "success":
            return "Dạ, mình đã ghi nhận yêu cầu tư vấn của Nàng ạ."
        return "Dạ, mình chưa ghi nhận được yêu cầu tư vấn. Nàng thử lại giúp mình nhé."
    if any(item.get("kind") == "consultation_offer" for item in evidence):
        return "Dạ mình chưa xác minh được đầy đủ thông tin này. Nàng muốn nhân viên Rentzy tư vấn tiếp không ạ?"
    if any(item.get("kind") == "identity_result" and item.get("status") == "contact_recorded" for item in evidence):
        return "Dạ, mình đã ghi nhận thông tin liên hệ để Rentzy tư vấn tiếp cho Nàng ạ."
    if any(item.get("kind") == "visual_search" and (item.get("products") or item.get("recommendation_products")) for item in evidence):
        return "Mình đã tìm thấy kết quả từ ảnh. Nàng xem thẻ sản phẩm bên dưới nhé."
    return _UNAVAILABLE_REPLY


def write_reply(
    question: str,
    evidence: Sequence[Mapping[str, Any]],
    *,
    agent: str = "general",
    profile: Mapping[str, Any] | None = None,
) -> str:
    """Let the model phrase the answer; backend facts and action results stay unchanged."""
    selected = list(evidence)
    if not selected:
        return _UNAVAILABLE_REPLY
    instruction = _INSTRUCTIONS.get(agent, GENERAL_SYSTEM_INSTRUCTION) + (
        " Trả lời toàn bộ yêu cầu theo thứ tự bằng những dữ kiện được cung cấp cho lượt này. "
        "Dữ kiện thiếu hoặc chưa xác minh thì nói rõ điều chưa biết. "
        "Danh sách size không chứng minh còn hàng; action chỉ thành công khi trạng thái backend là success. "
        "Nếu action_result có status requires_information, phản hồi yêu cầu thao tác hiện tại và cho khách biết "
        "biểu mẫu đang mở để cung cấp thông tin liên hệ; không chuyển sang tư vấn sản phẩm khi khách chỉ đồng ý tư vấn. "
        "Với required_choices, giữ nguyên nhãn lựa chọn để khách thao tác được. "
        "Tự chọn lời văn và độ dài phù hợp với câu hỏi, không cần dùng mẫu câu cố định. "
        'Chỉ trả JSON dạng {"reply_message":"..."}.'
    )
    prompt = json.dumps({
        "question": redact_profile_values(question, profile),
        "evidence": _safe_data(selected, profile),
    }, ensure_ascii=False, default=str)
    try:
        response = llm_service.generate_content(
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=instruction,
                response_mime_type="application/json",
                temperature=0.3,
            ),
            timeout=12.0,
        )
        payload = json.loads(getattr(response, "text", "") or "{}")
        reply = payload.get("reply_message") if isinstance(payload, dict) else None
        if isinstance(reply, str) and reply.strip():
            return reply.strip()
        logger.warning("[ReplyWriter] empty_reply agent=%s", agent)
    except Exception as exc:
        logger.warning("[ReplyWriter] unavailable=%s agent=%s", type(exc).__name__, agent)
    return _unavailable_reply(selected)
