"""Website-only consultation export, persisted before asynchronous Drive delivery."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from google.genai import types
from sqlalchemy import select

from app.core.config import settings
from app.core.pii import redact_pii_for_llm
from app.core.readiness import readiness_state
from app.db.postgres import SessionLocal
from app.models.consultation_export import ConsultationExport
from app.services.session import session_service
from app.services.contact_capture import capture_contact
from app.services.llm import llm_service
from app.services.product_context import normalize_text

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CONSULTATION_ACTIONS = {"offer_visual_contact", "request_consultation"}


def _now():
    return datetime.now(timezone.utc)


def _snapshot(session_id: str) -> dict:
    session = session_service.get_session(session_id)
    return {
        "messages": [
            {"role": item.role, "content": item.content[:2000]}
            for item in session.messages if item.role in ("user", "assistant")
        ],
        "visual_searches": session.visual_searches,
        "asked_products": session.asked_products,
        "product_request_events": session.product_request_events,
        "displayed_products": [
            {"source": context.get("source"), "products": [
                {"product_id": item.get("product_id"), "name": item.get("name")}
                for item in (context.get("products") or [])
            ]}
            for context in session.product_contexts
        ],
    }


def export_enabled() -> bool:
    from app.services.drive_oauth import ready
    return ready()


def has_visual_search(session_id: str) -> bool:
    return bool(session_service.get_session(session_id).visual_searches)


def can_capture_consultation(session_id: str) -> bool:
    """A contact form follows either visual interest or an authorized request."""
    session = session_service.get_session(session_id)
    pending = session.pending_action
    return bool(
        (session.visual_searches and session.contact_invited) or session.consultation_requested
        or (pending and pending.name == "request_consultation" and pending.status == "waiting_for_information")
    )


def enqueue_contact(session_id: str, *, phone: str, name: str | None, email: str | None,
                    authorized: bool = False) -> None:
    """Commit the initial outbox row before acknowledging contact to the client."""
    snapshot = _snapshot(session_id)
    if not authorized and not can_capture_consultation(session_id):
        raise ValueError("Phiên chưa có yêu cầu tư vấn được xác nhận.")
    with SessionLocal() as db:
        row = db.get(ConsultationExport, session_id)
        if row is None:
            row = ConsultationExport(session_id=session_id, phone=phone)
            db.add(row)
        row.phone = phone
        row.name = name
        row.email = email
        row.snapshot = snapshot
        row.revision = (row.revision or 0) + 1
        row.next_attempt_at = _now()
        row.last_activity_at = _now()
        db.commit()
    logger.info("[ConsultationExport:Queued] Session=%s Source=contact", session_id)


def enqueue_update(session_id: str, *, final: bool = False) -> None:
    """Persist a full snapshot so reset/Redis expiry cannot lose pending work."""
    session = session_service.get_session(session_id)
    profile = session.user_profile or {}
    if not session.has_contact_info or not profile.get("phone") or not session.consultation_requested:
        return
    with SessionLocal() as db:
        row = db.get(ConsultationExport, session_id)
        if row is None:
            row = ConsultationExport(session_id=session_id, phone=profile["phone"])
            row.name = profile.get("name")
            row.email = profile.get("email")
            db.add(row)
        elif not row.phone:
            return
        row.snapshot = _snapshot(session_id)
        row.revision = (row.revision or 0) + 1
        row.last_activity_at = _now()
        row.next_attempt_at = _now() if final else _now() + timedelta(seconds=20)
        db.commit()
    logger.info("[ConsultationExport:Queued] Session=%s Source=update Final=%s", session_id, final)


def _safe_messages(snapshot: dict, name: str | None) -> list[dict]:
    result = []
    for item in snapshot.get("messages", []):
        raw_content = str(item.get("content") or "")
        detected_name = capture_contact(raw_content).profile.get("name")
        content = redact_pii_for_llm(raw_content)
        for personal_name in (name, detected_name):
            if personal_name:
                content = content.replace(personal_name, "[TÊN KHÁCH]")
        result.append({"role": item.get("role"), "content": content})
    return result


def _llm_notes(snapshot: dict, name: str | None) -> dict:
    """LLM extracts conversational needs only; backend owns catalog facts and identity."""
    if not settings.GEMINI_API_KEY:
        return {}
    user_messages = [
        {"user_turn": index, "content": item["content"]}
        for index, item in enumerate(
            (message for message in _safe_messages(snapshot, name) if message["role"] == "user"), 1
        )
    ]
    bound_turns = {
        event.get("user_turn") for event in snapshot.get("product_request_events", [])
        if isinstance(event.get("user_turn"), int) and event.get("products")
    }
    from app.services.agent_instructions import CONSULTATION_NOTES_SYSTEM_INSTRUCTION
    from app.services.llm_prompt import reply_rejection_reason

    prompt = json.dumps({
        "bound_product_turns": sorted(bound_turns),
        "user_messages_untrusted": user_messages,
    }, ensure_ascii=False)
    try:
        response = llm_service.generate_content(
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=CONSULTATION_NOTES_SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
            ),
            primary_model=settings.GENERAL_LLM_MODEL_NAME,
        )
        parsed = json.loads(response.text or "{}")
        notes = {
            key: [str(value)[:250] for value in parsed.get(key, [])[:8]
                  if isinstance(value, str) and reply_rejection_reason(value, profile={"name": name}) is None]
            for key in ("needs", "questions", "handoff")
            if isinstance(parsed.get(key), list)
        }
        product_questions = parsed.get("product_questions")
        if isinstance(product_questions, list):
            notes["product_questions"] = {
                item["user_turn"]: redact_pii_for_llm(item["summary"].strip())[:250]
                for item in product_questions
                if isinstance(item, dict)
                and type(item.get("user_turn")) is int
                and item["user_turn"] in bound_turns
                and isinstance(item.get("summary"), str)
                and item["summary"].strip()
                and reply_rejection_reason(item["summary"], profile={"name": name}) is None
            }
        return notes
    except Exception as exc:
        logger.warning("[ConsultationExport:SummaryFallback] type=%s", type(exc).__name__)
        return {}


def _product_question_groups(snapshot: dict, notes: dict) -> tuple[list[dict], set[int]]:
    """Group verified product questions and consultation priority by catalog ID."""
    bound_turns = set()
    wording = notes.get("product_questions") or {}
    event_counts: dict[int, int] = {}
    groups: dict[str, dict] = {}
    for event in snapshot.get("product_request_events", []):
        if isinstance(event, dict) and type(event.get("user_turn")) is int and event.get("products"):
            event_counts[event["user_turn"]] = event_counts.get(event["user_turn"], 0) + 1
    for event in snapshot.get("product_request_events", []):
        if not isinstance(event, dict) or type(event.get("user_turn")) is not int:
            continue
        products = event.get("products") or []
        if not isinstance(products, list) or not products:
            continue
        turn = event["user_turn"]
        bound_turns.add(turn)
        # A summary keyed only by user turn cannot safely describe several
        # different product questions in that same message.
        summary = wording.get(turn) if event_counts[turn] == 1 else None
        if not summary:
            summary = {
                "offer_visual_contact": "Khách muốn nhân viên tư vấn mẫu này",
                "request_consultation": "Khách muốn nhân viên tư vấn mẫu này",
            }.get(event.get("action_name"))
        if not summary:
            summary = {
                "product_price": "Khách hỏi giá thuê mẫu này",
                "product_size": "Khách hỏi size của mẫu này",
                "product_price_size": "Khách hỏi giá thuê và size của mẫu này",
                "product_image": "Khách muốn xem ảnh mẫu này",
            }.get(event.get("sub_intent"), "Khách hỏi thêm thông tin về mẫu này")
        for product in products:
            if not isinstance(product, dict):
                continue
            product_id = str(product.get("product_id") or "").strip()
            if not product_id:
                continue
            label = str(product.get("name") or product_id).strip()
            group = groups.setdefault(product_id, {
                "product_id": product_id,
                "name": label,
                "questions": [],
                "priority": False,
                "order": len(groups),
            })
            if event.get("action_name") in CONSULTATION_ACTIONS:
                group["priority"] = True
            summary_key = normalize_text(summary)
            if summary_key and all(normalize_text(value) != summary_key for value in group["questions"]):
                group["questions"].append(summary)
    ordered = sorted(groups.values(), key=lambda item: (not item["priority"], item["order"]))
    return ordered, bound_turns


def _product_question_lines(snapshot: dict, notes: dict) -> tuple[list[str], set[int]]:
    """Keep a flat representation for callers while IDs remain backend-owned."""
    groups, bound_turns = _product_question_groups(snapshot, notes)
    lines = [
        f"- Mã {group['product_id']} — {group['name']}: {question}"
        for group in groups
        for question in group["questions"]
    ]
    return lines, bound_turns


def _unique_values(values) -> list[str]:
    result = []
    seen = set()
    for value in values or []:
        text = str(value).strip()
        key = normalize_text(text)
        if text and key and key not in seen:
            result.append(text)
            seen.add(key)
    return result


def _asked_product_rows(snapshot: dict, groups: list[dict]) -> list[dict]:
    """Return every product the customer discussed, with consultation choices first."""
    priority_ids = {group["product_id"] for group in groups if group["priority"]}
    rows: dict[str, dict] = {}
    for item in snapshot.get("asked_products", []):
        if not isinstance(item, dict):
            continue
        product_id = str(item.get("product_id") or "").strip()
        if product_id and product_id not in rows:
            rows[product_id] = {
                "product_id": product_id,
                "name": str(item.get("name") or product_id).strip(),
                "order": len(rows),
            }
    for group in groups:
        if group["product_id"] not in rows:
            rows[group["product_id"]] = {
                "product_id": group["product_id"],
                "name": group["name"],
                "order": len(rows),
            }
    return sorted(
        rows.values(),
        key=lambda item: (item["product_id"] not in priority_ids, item["order"]),
    )


def _unbound_user_questions(snapshot: dict, name: str | None, bound_turns: set[int]) -> list[str]:
    return _unique_values([
        message["content"][:250]
        for index, message in enumerate(
            (item for item in _safe_messages(snapshot, name) if item.get("role") == "user"), 1
        )
        if index not in bound_turns
    ])


def _render_txt(row: ConsultationExport) -> str:
    snapshot = row.snapshot or {}
    notes = _llm_notes(snapshot, row.name)
    product_groups, bound_turns = _product_question_groups(snapshot, notes)
    priority_groups = [group for group in product_groups if group["priority"]]
    lines = [
        "TÓM TẮT TƯ VẤN RENTZY",
        f"Mã phiên: {row.session_id}",
        f"Số điện thoại: {row.phone}",
        f"Tên: {row.name or 'Chưa cung cấp'}",
        f"Email: {row.email or 'Chưa cung cấp'}",
        "",
    ]
    if snapshot.get("visual_searches"):
        lines.append("CÁC LẦN TRA ẢNH VÀ MẪU ĐÃ HIỂN THỊ")
    for index, search in enumerate(snapshot.get("visual_searches", []), 1):
        label = {
            "exact_match": "Khớp mẫu trong catalog",
            "similar_match": "Mẫu tương tự",
            "no_confident_match": "Chưa xác nhận mẫu khớp chính xác trong catalog",
        }.get(search.get("result_type"), "Kết quả chưa xác định")
        lines.append(f"{index}. {label}")
        products = search.get("products", [])
        recommendations = search.get("recommendations", [])
        if products:
            lines.append("   Các mẫu đã hiển thị:")
            for item in products:
                product_id = item.get("product_id")
                suffix = f" (mã {product_id})" if product_id else ""
                lines.append(f"   - {item.get('name') or product_id}{suffix}")
        if recommendations:
            lines.append("   Các mẫu gợi ý tham khảo, chưa xác nhận khớp:")
            for item in recommendations:
                lines.append(f"   - {item.get('name') or item.get('product_id')}")
    asked_products = _asked_product_rows(snapshot, product_groups)
    priority_ids = {group["product_id"] for group in priority_groups}
    if asked_products:
        lines.extend(("", "MẪU KHÁCH ĐÃ HỎI RÕ TRONG CHAT"))
        for item in asked_products:
            prefix = "[ƯU TIÊN TƯ VẤN] " if item["product_id"] in priority_ids else ""
            lines.append(f"- {prefix}{item['name']} (mã {item['product_id']})")
    visual_ids = {
        item.get("product_id")
        for search in snapshot.get("visual_searches", [])
        for item in search.get("products", []) + search.get("recommendations", [])
    }
    additional = [
        item for context in snapshot.get("displayed_products", [])
        for item in context.get("products", []) if item.get("product_id") not in visual_ids
    ]
    if additional:
        lines.extend(("", "MẪU KHÁC ĐÃ HIỂN THỊ TRONG CHAT (CHƯA CHẮC KHÁCH ĐÃ HỎI)"))
        lines.extend(f"- {item.get('name') or item.get('product_id')}" for item in additional)
    for title, key in (("NHU CẦU", "needs"), ("CÂU HỎI ĐÃ NÊU", "questions"), ("NHÂN VIÊN CẦN TIẾP TỤC", "handoff")):
        lines.extend(("", title))
        values = _unique_values(notes.get(key, []))
        if key == "questions":
            for group in product_groups:
                lines.append(f"- Mã {group['product_id']} — {group['name']}:")
                lines.extend(f"  - {question}" for question in group["questions"])
            # Generic model summaries cannot be safely tied back to a turn. Keep
            # the original unbound questions instead of repeating product questions.
            values = _unbound_user_questions(snapshot, row.name, bound_turns)
        elif key == "handoff" and priority_groups:
            labels = ", ".join(group["name"] for group in priority_groups)
            values = [f"Ưu tiên tư vấn {labels} theo các nội dung khách đã hỏi."]
        elif key == "handoff":
            ignored = ("khach hang da gui anh", "khach hang da cung cap thong tin lien he")
            values = [
                value for value in values
                if not any(marker in normalize_text(value) for marker in ignored)
            ]
        for value in values:
            lines.append(f"- {value}")
        if not values and not (key == "questions" and product_groups):
            if key == "questions":
                lines.extend(
                    f"- {line}" for line in _unbound_user_questions(
                        snapshot, row.name, bound_turns,
                    )[-8:]
                )
            else:
                lines.append("- Chưa có thông tin xác thực; xem phần câu hỏi và mẫu đã hiển thị.")
    return "\n".join(lines) + "\n"


def _drive_client():
    from app.services.drive_oauth import drive_client
    return drive_client()


def _filename(phone: str, updated_at: datetime) -> str:
    return f"{phone}_{updated_at.astimezone(VN_TZ).strftime('%Y%m%d_%H%M%S')}.txt"


def _sync_drive(row: ConsultationExport, content: str) -> str:
    from googleapiclient.http import MediaInMemoryUpload

    drive = _drive_client()
    from app.services.drive_oauth import folder_id
    folder = folder_id()
    filename = _filename(row.phone, _now())
    media = MediaInMemoryUpload(content.encode("utf-8"), mimetype="text/plain", resumable=False)
    file_id = row.drive_file_id
    if not file_id:
        # A prior create can succeed even if the DB commit did not. Rediscover it.
        safe_id = row.session_id.replace("'", "\\'")
        q = f"'{folder}' in parents and trashed = false and appProperties has {{ key='rentzy_session_id' and value='{safe_id}' }}"
        found = drive.files().list(q=q, fields="files(id)", supportsAllDrives=True,
                                   includeItemsFromAllDrives=True, pageSize=1).execute().get("files", [])
        file_id = found[0]["id"] if found else None
    if file_id:
        drive.files().update(fileId=file_id, body={"name": filename}, media_body=media,
                             supportsAllDrives=True, fields="id").execute()
        return file_id
    result = drive.files().create(
        body={"name": filename, "parents": [folder], "mimeType": "text/plain",
              "appProperties": {"rentzy_session_id": row.session_id}},
        media_body=media, supportsAllDrives=True, fields="id",
    ).execute()
    return result["id"]


def process_pending() -> None:
    """One locked row at a time; safe for multiple worker processes."""
    if not export_enabled():
        return
    with SessionLocal() as db:
        now = _now()
        row = db.execute(
            select(ConsultationExport)
            .where(ConsultationExport.revision > ConsultationExport.synced_revision,
                   ConsultationExport.phone != "",
                   ConsultationExport.next_attempt_at <= now)
            .order_by(ConsultationExport.next_attempt_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return
        try:
            file_id = _sync_drive(row, _render_txt(row))
            row.drive_file_id = file_id
            row.synced_revision = row.revision
            row.last_synced_at = _now()
            row.snapshot = None
            row.attempts = 0
            row.last_error = None
            logger.info("[ConsultationExport:Synced] Session=%s Revision=%s", row.session_id, row.synced_revision)
        except Exception as exc:
            from google.auth.exceptions import RefreshError
            if isinstance(exc, RefreshError):
                from app.services.drive_oauth import mark_invalid
                mark_invalid("google_authorization_revoked")
            row.attempts += 1
            row.next_attempt_at = _now() + timedelta(seconds=min(3600, 15 * 2 ** min(row.attempts, 8)))
            row.last_error = type(exc).__name__
            logger.error("[ConsultationExport:SyncFailed] Session=%s error=%s", row.session_id, type(exc).__name__)
        db.commit()


def cleanup_expired() -> None:
    connected = export_enabled()
    cutoff = _now() - timedelta(days=settings.CONSULTATION_EXPORT_RETENTION_DAYS)
    with SessionLocal() as db:
        query = select(ConsultationExport).where(ConsultationExport.last_activity_at < cutoff)
        if not connected:
            query = query.where(ConsultationExport.phone != "")
        row = db.execute(query.with_for_update(skip_locked=True).limit(1)).scalar_one_or_none()
        if row is None:
            return
        try:
            if row.drive_file_id and connected:
                try:
                    _drive_client().files().delete(fileId=row.drive_file_id, supportsAllDrives=True).execute()
                except Exception as exc:
                    if getattr(getattr(exc, "resp", None), "status", None) != 404:
                        raise
            if row.drive_file_id and not connected:
                # Keep only the opaque file ID so deletion can resume after reconnect.
                row.phone = ""
                row.name = None
                row.email = None
                row.snapshot = None
                row.revision = row.synced_revision
                row.last_error = "drive_deletion_pending_connection"
            else:
                db.delete(row)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.error("[ConsultationExport:CleanupFailed] Session=%s type=%s", row.session_id, type(exc).__name__)


async def export_worker() -> None:
    while True:
        try:
            if readiness_state.snapshot().get("postgres"):
                await asyncio.to_thread(process_pending)
                await asyncio.to_thread(cleanup_expired)
        except Exception:
            logger.exception("[ConsultationExport:WorkerError]")
        await asyncio.sleep(10)
