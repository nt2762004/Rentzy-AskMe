"""Write one conversational answer from facts selected by backend agents."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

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
from app.agents.support.contact import SUPPORT_PHONE, SUPPORT_PHONE_DISPLAY
from app.core.observability import record_failure

logger = logging.getLogger(__name__)

_INSTRUCTIONS = {
    "product": PRODUCT_SYSTEM_INSTRUCTION,
    "overview": OVERVIEW_SYSTEM_INSTRUCTION,
    "support": SUPPORT_SYSTEM_INSTRUCTION,
    "booking": BOOKING_SYSTEM_INSTRUCTION,
    "general": GENERAL_SYSTEM_INSTRUCTION,
}
_PUBLIC_CONTACT_VALUES = (SUPPORT_PHONE, SUPPORT_PHONE_DISPLAY)
_OUTPUT_URL_RE = re.compile(r"https?://[^\s<>\])}]+", re.I)
_UNSAFE_MARKUP_RE = re.compile(r"(?i)<\s*(?:script|iframe|object|embed)\b|\b(?:javascript|data):|\bon\w+\s*=")
_OUTPUT_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_OUTPUT_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|0)(?:[\s.()_-]*\d){9}(?!\d)")
_PUBLIC_OUTPUT_URLS = {"https://maps.app.goo.gl/ShHNabftWGUSmy6N6", "https://rentzy.vn/member-ship/", "https://rentzy.vn/all-categories"}


class ReplyWriterError(RuntimeError):
    """The model did not produce a usable answer; callers must expose an error state."""

    code = "reply_generation_failed"

    def __init__(self, detail: str = "reply_generation_failed") -> None:
        self.detail = detail
        record_failure("reply_writer", detail)
        super().__init__(detail)


SAFE_REPLY_FALLBACK = (
    "Xin lỗi, mình chưa thể tạo câu trả lời lúc này. "
    "Bạn có thể thử lại sau ít phút hoặc chọn kết nối với nhân viên Rentzy."
)


def safe_reply_fallback() -> str:
    """Return a non-authoritative response when phrasing fails.

    The fallback intentionally contains no product, availability, customer, or
    action claims. Backend callers keep the structured error code separately.
    """
    return SAFE_REPLY_FALLBACK


def _approved_urls(value: Any) -> set[str]:
    """Return exact links that authoritative backend evidence allows us to repeat."""
    approved = {item.rstrip("/") for item in _PUBLIC_OUTPUT_URLS}
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key == "available_actions" and isinstance(item, (list, tuple)):
                for action in item:
                    if not isinstance(action, Mapping) or not action.get("type"):
                        continue
                    action_url = action.get("url")
                    if isinstance(action_url, str):
                        parsed = urlsplit(action_url)
                        if parsed.scheme == "https" and parsed.hostname:
                            approved.add(action_url.rstrip("/"))
            if key in {"product_detail_url", "detail_url", "map_url", "source_url", "url"} and isinstance(item, str):
                parsed = urlsplit(item)
                host = (parsed.hostname or "").lower()
                if parsed.scheme == "https" and (host == "rentzy.vn" or host.endswith(".rentzy.vn") or item in _PUBLIC_OUTPUT_URLS):
                    approved.add(item.rstrip("/"))
            approved.update(_approved_urls(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            approved.update(_approved_urls(item))
    return approved


def _product_image_template_reply(evidence: Sequence[Mapping[str, Any]]) -> str | None:
    """Render an image replay from grounded session data without involving the LLM."""
    if len(evidence) != 1:
        return None
    item = evidence[0]
    if item.get("kind") != "product_image" or item.get("status") != "shown":
        return None

    product = item.get("product")
    raw_name = product.get("name") if isinstance(product, Mapping) else None
    name = " ".join(raw_name.split()) if isinstance(raw_name, str) else ""
    # Product media belongs to the structured card, never to reply prose. If a
    # catalog label contains markup/contact/URL-like content, keep the template
    # useful without echoing that untrusted display value.
    unsafe_name = (
        len(name) > 160
        or bool(_UNSAFE_MARKUP_RE.search(name))
        or bool(_OUTPUT_URL_RE.search(name))
        or bool(_OUTPUT_EMAIL_RE.search(name))
        or bool(_OUTPUT_PHONE_RE.search(name))
    )
    if name and not unsafe_name:
        return f"Đây là ảnh của mẫu {name} mà bạn vừa xem."
    return "Đây là ảnh mẫu bạn vừa xem."


def _authoritative_template_reply(evidence: Sequence[Mapping[str, Any]]) -> str | None:
    """Use backend prose when the complete turn has a deterministic response."""
    product_image_reply = _product_image_template_reply(evidence)
    if product_image_reply:
        return product_image_reply

    replies: list[str] = []
    for item in evidence:
        if (
            item.get("kind") != "action_result"
            or item.get("status") != "success"
            or item.get("response_mode") != "template"
        ):
            return None
        reply = item.get("template_reply")
        if not isinstance(reply, str) or not reply.strip():
            return None
        normalized = reply.strip()
        if normalized not in replies:
            replies.append(normalized)
    return "\n\n".join(replies) if replies else None


def _check_output_safety(reply: str, evidence: Sequence[Mapping[str, Any]]) -> None:
    if _UNSAFE_MARKUP_RE.search(reply):
        raise ReplyWriterError("unsafe_model_output")
    if _OUTPUT_EMAIL_RE.search(reply):
        raise ReplyWriterError("unapproved_contact")
    official_number = re.sub(r"\D", "", SUPPORT_PHONE)
    for match in _OUTPUT_PHONE_RE.finditer(reply):
        number = re.sub(r"\D", "", match.group())
        if number not in {official_number, "84" + official_number[1:]}:
            raise ReplyWriterError("unapproved_contact")
    allowed = _approved_urls(evidence)
    for raw in _OUTPUT_URL_RE.findall(reply):
        if raw.rstrip(".,;:!?/") not in allowed:
            raise ReplyWriterError("unapproved_url")


def _redact_evidence_text(value: str, profile: Mapping[str, Any] | None) -> str:
    """Keep backend-approved public contact details while masking customer PII."""
    protected = value
    for index, contact in enumerate(_PUBLIC_CONTACT_VALUES):
        protected = protected.replace(contact, f"__RENTZY_PUBLIC_CONTACT_{index}__")
    safe = redact_profile_values(protected, profile)
    for index, contact in enumerate(_PUBLIC_CONTACT_VALUES):
        safe = safe.replace(f"__RENTZY_PUBLIC_CONTACT_{index}__", contact)
    return safe


def _safe_data(value: Any, profile: Mapping[str, Any] | None) -> Any:
    """Remove customer identifiers before sending backend evidence to the model."""
    if isinstance(value, Mapping):
        return {
            str(key): _safe_data(item, profile)
            for key, item in value.items()
            if str(key).lower() not in {"email", "full_name", "customer_name", "address", "image_bytes"}
            and (str(key).lower() != "phone" or item in _PUBLIC_CONTACT_VALUES)
        }
    if isinstance(value, (list, tuple)):
        return [_safe_data(item, profile) for item in value]
    if isinstance(value, str):
        return _redact_evidence_text(value, profile)
    return value if value is None or isinstance(value, (bool, int, float)) else str(value)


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
        raise ReplyWriterError("no_evidence")
    template_reply = _authoritative_template_reply(selected)
    if template_reply:
        _check_output_safety(template_reply, selected)
        return template_reply
    instruction = _INSTRUCTIONS.get(agent, GENERAL_SYSTEM_INSTRUCTION) + (
        " Trả lời toàn bộ yêu cầu theo thứ tự bằng những dữ kiện được cung cấp cho lượt này. "
        "Dữ kiện thiếu hoặc chưa xác minh thì nói rõ điều chưa biết. "
        "Danh sách size không chứng minh còn hàng; action chỉ thành công khi trạng thái backend là success. "
        "Nếu action_result có status requires_information, phản hồi yêu cầu thao tác hiện tại và cho khách biết "
        "biểu mẫu đang mở để cung cấp thông tin liên hệ; không chuyển sang tư vấn sản phẩm khi khách chỉ đồng ý tư vấn. "
        "Khi product_facts có purpose consultation_selection, chỉ xác nhận mẫu khách chọn và trạng thái tư vấn; "
        "không chủ động nhắc giá hoặc size nếu khách không hỏi trong lượt này. Nếu cần nhắc lại, phải sao chép đúng "
        "giá và size trong product_facts, không tính, làm tròn, thay thế hoặc suy đoán giá trị khác. "
        "Với required_choices, giữ nguyên nhãn lựa chọn để khách thao tác được. "
        "Khi backend đã ghi nhận liên hệ và cung cấp consultation_follow_up, hãy thông báo nhân viên sẽ liên hệ "
        "trong đúng số giờ làm việc và trước đúng thời hạn được cung cấp. Không tự đổi, tính lại hoặc hứa một thời hạn khác. "
        "Khi clarification có reason classifier_unavailable, hãy hỏi khách diễn đạt lại yêu cầu theo cách tự nhiên; "
        "không nói toàn bộ dịch vụ hoặc hệ thống đang không khả dụng. "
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
        raw_text = getattr(response, "text", "") or ""
        try:
            payload = json.loads(raw_text)
            reply = payload.get("reply_message") if isinstance(payload, dict) else None
        except json.JSONDecodeError:
            reply = raw_text
        if isinstance(reply, str) and reply.strip():
            _check_output_safety(reply, selected)
            return reply.strip()
        logger.warning("[ReplyWriter] empty_reply agent=%s", agent)
    except ReplyWriterError:
        raise
    except Exception as exc:
        logger.warning("[ReplyWriter] unavailable=%s agent=%s", type(exc).__name__, agent)
        raise ReplyWriterError("model_unavailable") from exc
    raise ReplyWriterError("invalid_model_output")


def render_node_evidence(state: Mapping[str, Any], result: Mapping[str, Any], *, agent: str) -> dict[str, Any]:
    """Compatibility path for direct agent/graph calls outside the turn orchestrator."""
    output = dict(result)
    raw_evidence = output.get("reply_evidence")
    evidence = raw_evidence if isinstance(raw_evidence, list) else [raw_evidence] if isinstance(raw_evidence, Mapping) else []
    try:
        output["reply_message"] = write_reply(
            str(state.get("message") or ""), evidence, agent=agent,
            profile=state.get("user_profile"),
        )
        output["reply_error"] = None
    except ReplyWriterError as exc:
        output["reply_message"] = safe_reply_fallback()
        output["reply_error"] = exc.code
    except Exception as exc:
        logger.error("[ReplyWriter:NodeError] type=%s", type(exc).__name__)
        output["reply_message"] = safe_reply_fallback()
        output["reply_error"] = "reply_generation_failed"
    return output
