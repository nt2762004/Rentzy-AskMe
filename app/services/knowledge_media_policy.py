"""Session-aware policy controlling when knowledge reference images are attached."""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.schemas.chat import SessionState
from app.services.product_context import is_product_image_request, normalize_text

logger = logging.getLogger(__name__)

POLICY_ONCE_PER_SESSION = "once_per_session"
POLICY_ON_REQUEST = "on_request"
POLICY_ALWAYS = "always"
DEFAULT_KNOWLEDGE_MEDIA_POLICY = POLICY_ONCE_PER_SESSION
_VALID_MEDIA_POLICIES = {POLICY_ONCE_PER_SESSION, POLICY_ON_REQUEST, POLICY_ALWAYS}

# Future topics or sub_intents can opt into "on_request" or "always" without
# touching retrieval or widget rendering logic.
TOPIC_MEDIA_POLICIES: Dict[str, str] = {
    "membership_info": POLICY_ONCE_PER_SESSION,
    "deposit_policy": POLICY_ONCE_PER_SESSION,
    "deposit_refund": POLICY_ONCE_PER_SESSION,
    "rental_pricing": POLICY_ONCE_PER_SESSION,
    "receive_and_return": POLICY_ONCE_PER_SESSION,
    "brand_import_policy": POLICY_ONCE_PER_SESSION,
}

_VISUAL_UPLOAD_RE = re.compile(r"\b(?:tim|kiem|tra)\b.*\b(?:bang|qua|tu)\s+(?:anh|hinh)\b")
_IMAGE_NOUN_RE = re.compile(r"\b(?:anh|hinh|hinh anh|poster|banner|minh hoa|bang anh|screenshot)\b")
_IMAGE_REQUEST_VERB_RE = re.compile(
    r"\b(?:xem|cho xem|gui|gui lai|cho xin|xin|hien|hien thi|show|mo|co)\b"
)
_KNOWLEDGE_TOPIC_CUES_RE = re.compile(
    r"\b(?:tai lieu|minh hoa|goi|thanh vien|membership|uu dai|special|chinh sach|quy dinh|"
    r"dieu khoan|bang gia|phi ship|ship|van chuyen|giao nhan|coc|hoan coc|voucher|sinh nhat|bang size)\b"
)
_EXPLICIT_REPLAY_CUES_RE = re.compile(r"\b(?:gui lai|xem lai|mo lai|cho xem lai)\b")
_EXPLICIT_PRODUCT_NOUN_RE = re.compile(
    r"\b(?:mau|san pham|vay|dam|ao|chan vay|set|quan|bo|cai|chiec|trang phuc)\b"
)


def is_knowledge_image_request(message: str) -> bool:
    """Return True when the customer explicitly asks to see a policy/knowledge image."""
    text = normalize_text(message)
    if not text or not _IMAGE_NOUN_RE.search(text):
        return False
    if _VISUAL_UPLOAD_RE.search(text):
        return False
    has_knowledge_cue = bool(_KNOWLEDGE_TOPIC_CUES_RE.search(text))
    has_product_noun = bool(_EXPLICIT_PRODUCT_NOUN_RE.search(text))
    if not has_knowledge_cue and has_product_noun and is_product_image_request(message):
        return False
    asks_for_image = bool(_IMAGE_REQUEST_VERB_RE.search(text))
    if asks_for_image and (has_knowledge_cue or not has_product_noun):
        return True
    return has_knowledge_cue and bool(re.search(r"\b(?:anh|hinh)\b", text))


def resolve_media_policy(
    source: Optional[Mapping[str, Any]] = None,
    *,
    sub_intents: Sequence[str] = (),
) -> str:
    """Resolve the active display policy for a source item or turn sub-intent."""
    if isinstance(source, Mapping):
        explicit = str(source.get("media_policy") or "").strip().lower()
        if explicit in _VALID_MEDIA_POLICIES:
            return explicit
        src_topic = str(source.get("topic") or "").strip().lower()
        if src_topic in TOPIC_MEDIA_POLICIES:
            return TOPIC_MEDIA_POLICIES[src_topic]
    for sub_intent in sub_intents:
        key = str(sub_intent or "").strip().lower()
        if key in TOPIC_MEDIA_POLICIES:
            return TOPIC_MEDIA_POLICIES[key]
    return DEFAULT_KNOWLEDGE_MEDIA_POLICY


def _tokenize_title(value: str) -> set[str]:
    return {tok for tok in normalize_text(value).split() if len(tok) >= 2}


def _select_replay_entries(
    message: str,
    shown_entries: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Pick previously shown asset entries relevant to an explicit replay ask."""
    valid = [
        dict(entry)
        for entry in shown_entries
        if isinstance(entry, Mapping) and str(entry.get("asset_url") or "").strip()
    ]
    if not valid:
        return []
    msg_tokens = _tokenize_title(message)
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for entry in valid:
        title_tokens = _tokenize_title(
            f"{entry.get('document_title') or ''} {entry.get('topic') or ''}"
        )
        overlap = len(msg_tokens & title_tokens)
        if overlap > 0:
            scored.append((overlap, entry))
    if scored:
        best_score = max(score for score, _ in scored)
        return [entry for score, entry in scored if score == best_score]
    if _EXPLICIT_REPLAY_CUES_RE.search(normalize_text(message)) or "minh hoa" in normalize_text(message):
        latest_doc_id = str(valid[-1].get("document_id") or "")
        return [
            entry for entry in valid
            if str(entry.get("document_id") or "") == latest_doc_id
        ]
    return []


def _verify_active_replay_sources(
    entries: Sequence[Mapping[str, Any]],
    *,
    db_session_factory: Optional[Callable[[], Any]] = None,
) -> List[Dict[str, Any]]:
    """Re-verify archived session asset references against current DB active documents."""
    doc_ids = [
        str(entry.get("document_id") or "").strip()
        for entry in entries
        if str(entry.get("document_id") or "").strip()
    ]
    active_urls_by_doc: Dict[str, List[str]] = {}
    verified_against_non_empty_db = False
    if doc_ids:
        try:
            from app.db.postgres import SessionLocal
            from app.services.ingestion import (
                IngestionService,
                is_document_allowed_by_db,
                load_document_status_map,
            )

            factory = db_session_factory or SessionLocal
            db = factory()
            try:
                status_by_id, has_any_docs = load_document_status_map(db, doc_ids)
                verified_against_non_empty_db = bool(has_any_docs)
                allowed_ids = [
                    doc_id
                    for doc_id in list(dict.fromkeys(doc_ids))
                    if is_document_allowed_by_db(doc_id, status_by_id, has_any_docs, expected_status="active")
                ]
                if allowed_ids:
                    active_urls_by_doc = IngestionService.list_active_asset_urls_by_document_ids(db, allowed_ids)
            finally:
                db.close()
        except Exception as exc:
            logger.warning("[KnowledgeMediaPolicy:ReplayCheckSkipped] error=%s", type(exc).__name__)
            active_urls_by_doc = {}
            verified_against_non_empty_db = False

    grouped: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        doc_id = str(entry.get("document_id") or "").strip()
        fallback_url = str(entry.get("asset_url") or "").strip()
        if doc_id and doc_id in active_urls_by_doc:
            urls = active_urls_by_doc.get(doc_id) or []
        elif doc_id and verified_against_non_empty_db:
            urls = []
        else:
            urls = [fallback_url] if fallback_url else []
        if not urls:
            continue
        key = doc_id or fallback_url
        if key not in grouped:
            grouped[key] = {
                "chunk_id": f"replay:{doc_id or 'asset'}",
                "document_id": doc_id,
                "document_title": str(entry.get("document_title") or "Tài liệu Rentzy").strip() or "Tài liệu Rentzy",
                "topic": str(entry.get("topic") or "").strip(),
                "asset_urls": [],
                "asset_display_reason": "explicit_request_replay",
            }
        for url in urls:
            if url not in grouped[key]["asset_urls"]:
                grouped[key]["asset_urls"].append(url)
    return list(grouped.values())


def _rewrite_suppressed_evidence(
    evidence: Sequence[Mapping[str, Any]],
    updated_sources: Sequence[Mapping[str, Any]],
    suppressed_titles: Sequence[str],
    kept_urls: set[str],
    suppressed_urls: set[str],
) -> List[Dict[str, Any]]:
    """Synchronize evidence payloads so the writer never promises hidden attachments."""
    source_by_chunk = {
        str(src.get("chunk_id") or ""): dict(src)
        for src in updated_sources
        if isinstance(src, Mapping) and src.get("chunk_id")
    }
    suppressed_title_set = {title for title in suppressed_titles if title}
    rewritten: List[Dict[str, Any]] = []
    for item in evidence:
        if not isinstance(item, Mapping):
            continue
        copy_item = dict(item)
        if isinstance(copy_item.get("sources"), list):
            synced = []
            for src in copy_item["sources"]:
                if not isinstance(src, Mapping):
                    continue
                src_copy = dict(src)
                cid = str(src_copy.get("chunk_id") or "")
                if cid and cid in source_by_chunk:
                    src_copy["asset_urls"] = list(source_by_chunk[cid].get("asset_urls") or [])
                else:
                    src_copy["asset_urls"] = [
                        url for url in (src_copy.get("asset_urls") or [])
                        if str(url or "").strip() in kept_urls
                    ]
                synced.append(src_copy)
            copy_item["sources"] = synced

        for field in ("facts", "knowledge_chunks"):
            raw_list = copy_item.get(field)
            if not isinstance(raw_list, list):
                continue
            new_list: List[Any] = []
            for entry in raw_list:
                if isinstance(entry, str) and entry.startswith("[Hình ảnh tham khảo:") and "đính kèm bên dưới" in entry:
                    if kept_urls:
                        new_list.append(entry)
                    else:
                        title_match = re.match(r"\[Hình ảnh tham khảo:\s*([^\]]+)\]", entry)
                        title = title_match.group(1).strip() if title_match else "Tài liệu Rentzy"
                        new_list.append(
                            f"[Hình ảnh tham khảo: {title}] Ảnh minh họa này đã được gửi trước đó trong cuộc trò chuyện; "
                            "trả lời dựa trên thông tin đã biết và KHÔNG nói là đang đính kèm ảnh bên dưới."
                        )
                else:
                    new_list.append(entry)
            copy_item[field] = new_list

        if copy_item.get("kind") in {"overview", "knowledge"} and suppressed_urls and not kept_urls:
            copy_item["knowledge_media_note"] = (
                "Ảnh minh họa cho tài liệu này đã được gửi trước đó (hoặc chưa được khách yêu cầu xem lại), "
                "nên lượt này không đính kèm ảnh; KHÔNG nhắc 'tài liệu minh họa bên dưới'."
            )
            if suppressed_title_set:
                copy_item["suppressed_media_titles"] = sorted(suppressed_title_set)
        rewritten.append(copy_item)
    return rewritten


def apply_knowledge_media_policy(
    message: str,
    sources: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    session: Optional[SessionState],
    *,
    sub_intents: Sequence[str] = (),
    db_session_factory: Optional[Callable[[], Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Filter or replay knowledge asset URLs based on session state and explicit requests."""
    explicit_request = is_knowledge_image_request(message)
    shown_entries = list(getattr(session, "shown_knowledge_assets", None) or [])
    shown_urls = {
        str(entry.get("asset_url") or "").strip()
        for entry in shown_entries
        if isinstance(entry, Mapping) and str(entry.get("asset_url") or "").strip()
    }

    updated_sources: List[Dict[str, Any]] = []
    kept_urls: set[str] = set()
    suppressed_urls: set[str] = set()
    suppressed_titles: List[str] = []

    for raw_src in sources or ():
        if not isinstance(raw_src, Mapping):
            continue
        src = dict(raw_src)
        urls = [str(u).strip() for u in (src.get("asset_urls") or []) if str(u or "").strip()]
        if not urls:
            src["asset_urls"] = []
            updated_sources.append(src)
            continue

        policy = resolve_media_policy(src, sub_intents=sub_intents)
        title = str(src.get("document_title") or "Tài liệu Rentzy").strip()
        if explicit_request:
            kept = urls
            src["asset_display_reason"] = "explicit_request"
        elif policy == POLICY_ALWAYS:
            kept = urls
        elif policy == POLICY_ON_REQUEST:
            kept = []
            suppressed_urls.update(urls)
            suppressed_titles.append(title)
        else:
            kept = [url for url in urls if url not in shown_urls]
            dropped = [url for url in urls if url in shown_urls]
            if dropped:
                suppressed_urls.update(dropped)
                suppressed_titles.append(title)

        src["asset_urls"] = kept
        kept_urls.update(kept)
        updated_sources.append(src)

    updated_evidence = list(evidence)
    if explicit_request and not kept_urls and shown_entries:
        replay_candidates = _select_replay_entries(message, shown_entries)
        replay_sources = _verify_active_replay_sources(
            replay_candidates, db_session_factory=db_session_factory,
        )
        if replay_sources:
            updated_sources.extend(replay_sources)
            for src in replay_sources:
                kept_urls.update(src.get("asset_urls") or [])
            updated_evidence.append({
                "kind": "knowledge_image_replay",
                "status": "shown",
                "documents": [
                    {
                        "document_id": src.get("document_id"),
                        "document_title": src.get("document_title"),
                    }
                    for src in replay_sources
                ],
                "note": "Khách đang yêu cầu xem lại ảnh tài liệu; ảnh đã được đính kèm bên dưới để bạn giới thiệu ngắn gọn.",
            })

    updated_evidence = _rewrite_suppressed_evidence(
        updated_evidence,
        updated_sources,
        suppressed_titles,
        kept_urls,
        suppressed_urls,
    )
    newly_shown_sources = [src for src in updated_sources if src.get("asset_urls")]
    return updated_sources, updated_evidence, newly_shown_sources
