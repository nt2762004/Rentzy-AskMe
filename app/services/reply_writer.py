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


def _authoritative_template_segments(evidence: Sequence[Mapping[str, Any]]) -> list[str] | None:
    """Return deterministic backend prose segments when the whole turn uses templates."""
    product_image_reply = _product_image_template_reply(evidence)
    if product_image_reply:
        return [product_image_reply]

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
    return replies or None


def _authoritative_template_reply(evidence: Sequence[Mapping[str, Any]]) -> str | None:
    """Use backend prose when the complete turn has a deterministic response."""
    segments = _authoritative_template_segments(evidence)
    return "\n\n".join(segments) if segments else None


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


_VALID_SEGMENT_TOPICS = {"product", "overview", "support", "booking", "general"}
_MAX_REPLY_SEGMENTS = 4
_TOPIC_HINTS_PRODUCT = re.compile(r"\b(?:mẫu|váy|đầm|set|áo|chân váy|size|có sẵn|sắp về|thuê lẻ|giá thuê)\b", re.I)
_TOPIC_HINTS_OVERVIEW = re.compile(r"\b(?:gói|membership|hội viên|chính sách|cọc|ship|vận chuyển|phụ thu|giặt|đổi|trả)\b", re.I)
_COMMON_WRITER_RULES = (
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
    "Khi overview hoặc knowledge có knowledge_media_note không đính kèm ảnh, tuyệt đối không nhắc 'tài liệu minh họa bên dưới' hay 'ảnh đính kèm'. "
    "Tự chọn lời văn và độ dài phù hợp với câu hỏi, không cần dùng mẫu câu cố định. "
)
_SEGMENTED_FORMAT_RULES = (
    "Nếu câu hỏi/evidence gồm nhiều chủ đề hoặc câu hỏi độc lập (tối đa 4 ý), tách câu trả lời thành 1 đến 4 đoạn tự nhiên "
    'trong "reply_segments" theo thứ tự câu hỏi của khách. Nếu chỉ có 1 chủ đề hoặc câu trả lời ngắn gọn, giữ đúng 1 đoạn. '
    "Tuyệt đối không cắt ngang bảng markdown (|...|) hay danh sách cùng một mục. "
    'Chỉ trả JSON dạng {"reply_segments":[{"text":"...","topic":"product|overview|support|booking|general"}],"reply_message":"..."}.'
)


def _normalize_topic(topic: Any, *, fallback: str = "general") -> str:
    value = str(topic or "").strip().lower()
    return value if value in _VALID_SEGMENT_TOPICS else fallback


def _is_atomic_markdown_block(block: str) -> bool:
    """Return True for markdown tables that should never be split across bubbles."""
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    return bool(lines) and all(line.startswith("|") for line in lines)


def _fallback_split_segments(text: str, *, max_segments: int = _MAX_REPLY_SEGMENTS) -> list[str]:
    """Split a long multi-paragraph reply only when paragraphs stand cleanly on their own."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    paragraphs = [part.strip() for part in re.split(r"\n{2,}", cleaned) if part.strip()]
    if len(paragraphs) <= 1 or len(cleaned) < 180:
        return [cleaned]
    merged: list[str] = []
    for part in paragraphs:
        is_list_item = bool(re.match(r"^(?:[-*•]|\d+[.)]|#{1,4}\s|\*\*[^*]+\*\*:?\s*$)", part))
        if merged and (
            _is_atomic_markdown_block(part)
            or (is_list_item and len(merged[-1]) < 120)
            or len(merged[-1]) < 45
        ):
            merged[-1] = f"{merged[-1]}\n\n{part}"
        else:
            merged.append(part)
    if len(merged) > max_segments:
        merged = merged[: max_segments - 1] + ["\n\n".join(merged[max_segments - 1 :])]
    return merged


def _cap_segments(
    segments: list[str], topics: list[str], *, max_segments: int = _MAX_REPLY_SEGMENTS,
) -> tuple[list[str], list[str]]:
    """Keep at most max_segments bubbles without dropping trailing content."""
    if len(segments) <= max_segments:
        return segments, topics
    head_segs = segments[: max_segments - 1]
    tail_seg = "\n\n".join(segments[max_segments - 1 :])
    head_topics = topics[: max_segments - 1]
    tail_topic = topics[max_segments - 1] if len(topics) >= max_segments else "general"
    return head_segs + [tail_seg], head_topics + [tail_topic]


def _parse_segmented_payload(
    raw_text: str, *, default_topic: str = "general", allow_fallback_split: bool = False,
) -> tuple[list[str], list[str]]:
    """Parse {"reply_segments": ..., "reply_message": ...} into clean (segments, topics)."""
    text_blob = (raw_text or "").strip()
    segments: list[str] = []
    topics: list[str] = []
    fallback_message = ""
    try:
        payload = json.loads(text_blob)
    except json.JSONDecodeError:
        payload = None

    if isinstance(payload, dict):
        raw_segments = payload.get("reply_segments")
        if isinstance(raw_segments, list):
            for entry in raw_segments:
                if isinstance(entry, Mapping):
                    seg_text = str(entry.get("text") or "").strip()
                    seg_topic = _normalize_topic(entry.get("topic"), fallback=default_topic)
                elif isinstance(entry, str):
                    seg_text = entry.strip()
                    seg_topic = default_topic
                else:
                    continue
                if seg_text:
                    segments.append(seg_text)
                    topics.append(seg_topic)
        raw_msg = payload.get("reply_message")
        if isinstance(raw_msg, str) and raw_msg.strip():
            fallback_message = raw_msg.strip()
    elif text_blob and not text_blob.startswith("{"):
        fallback_message = text_blob

    if not segments and fallback_message:
        segments = _fallback_split_segments(fallback_message) if allow_fallback_split else [fallback_message]
        topics = [default_topic] * len(segments)

    return _cap_segments(segments, topics)


def _infer_segment_topic(text: str, explicit_topic: str) -> str:
    if explicit_topic in {"product", "overview", "booking", "support"}:
        return explicit_topic
    if _TOPIC_HINTS_PRODUCT.search(text):
        return "product"
    if _TOPIC_HINTS_OVERVIEW.search(text):
        return "overview"
    return explicit_topic or "general"


def map_segment_attachments(
    segments: Sequence[str],
    segment_topics: Sequence[str],
    *,
    has_products: bool = False,
    has_sources: bool = False,
    has_actions: bool = False,
    has_options: bool = False,
    require_contact: bool = False,
) -> list[list[str]]:
    """Assign each structured attachment group to the segment bubble where it belongs."""
    count = len(segments)
    if count <= 0:
        return []
    mapped: list[list[str]] = [[] for _ in range(count)]
    resolved_topics = [
        _infer_segment_topic(segments[idx], segment_topics[idx] if idx < len(segment_topics) else "general")
        for idx in range(count)
    ]
    last_idx = count - 1

    if has_products:
        product_idx = next((idx for idx, topic in enumerate(resolved_topics) if topic == "product"), last_idx)
        mapped[product_idx].append("products")
    if has_sources:
        overview_idx = next(
            (idx for idx, topic in enumerate(resolved_topics) if topic in {"overview", "booking", "support"}),
            last_idx,
        )
        mapped[overview_idx].append("knowledge_assets")
    if has_options:
        mapped[last_idx].append("suggested_options")
    if has_actions:
        mapped[last_idx].append("actions")
    if require_contact:
        mapped[last_idx].append("contact_form")
    return mapped


def _invoke_reply_writer(
    question: str,
    selected: Sequence[Mapping[str, Any]],
    *,
    agent: str,
    profile: Mapping[str, Any] | None,
    segmented: bool,
) -> tuple[list[str], list[str]]:
    default_topic = _normalize_topic(agent)
    template_segments = _authoritative_template_segments(selected)
    if template_segments:
        for seg in template_segments:
            _check_output_safety(seg, selected)
        joined = "\n\n".join(template_segments)
        _check_output_safety(joined, selected)
        if not segmented:
            return [joined], [default_topic]
        return _cap_segments(template_segments, [default_topic] * len(template_segments))

    tail = _SEGMENTED_FORMAT_RULES if segmented else 'Chỉ trả JSON dạng {"reply_message":"..."}.'
    instruction = _INSTRUCTIONS.get(agent, GENERAL_SYSTEM_INSTRUCTION) + _COMMON_WRITER_RULES + tail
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
        multi_domain = segmented and len({str(item.get("kind") or "") for item in selected}) > 1
        segments, topics = _parse_segmented_payload(
            raw_text, default_topic=default_topic, allow_fallback_split=multi_domain,
        )
        if segments:
            for seg in segments:
                _check_output_safety(seg, selected)
            joined = "\n\n".join(segments)
            _check_output_safety(joined, selected)
            if not segmented:
                return [joined], [default_topic]
            return segments, topics
        logger.warning("[ReplyWriter] empty_reply agent=%s", agent)
    except ReplyWriterError:
        raise
    except Exception as exc:
        logger.warning("[ReplyWriter] unavailable=%s agent=%s", type(exc).__name__, agent)
        raise ReplyWriterError("model_unavailable") from exc
    raise ReplyWriterError("invalid_model_output")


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
    segments, _ = _invoke_reply_writer(question, selected, agent=agent, profile=profile, segmented=False)
    return segments[0]


def write_segmented_reply(
    question: str,
    evidence: Sequence[Mapping[str, Any]],
    *,
    agent: str = "general",
    profile: Mapping[str, Any] | None = None,
    has_products: bool = False,
    has_sources: bool = False,
    has_actions: bool = False,
    has_options: bool = False,
    require_contact: bool = False,
) -> tuple[str, list[str], list[list[str]]]:
    """Compose 1-4 coherent reply bubbles and map structured attachments to each segment."""
    selected = list(evidence)
    if not selected:
        raise ReplyWriterError("no_evidence")
    segments, topics = _invoke_reply_writer(question, selected, agent=agent, profile=profile, segmented=True)
    full_reply = "\n\n".join(segments)
    attachments = map_segment_attachments(
        segments,
        topics,
        has_products=has_products,
        has_sources=has_sources,
        has_actions=has_actions,
        has_options=has_options,
        require_contact=require_contact,
    )
    return full_reply, segments, attachments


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
