"""Backend-owned conversational identity and customer contact workflows."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any, Callable, Dict, Optional, Tuple

from app.core.contact_policy import (
    is_public_hotline_request,
    is_public_support_contact_request,
    is_public_zalo_request,
)
from app.core.pii import mask_phone
from app.services.contact_capture import (
    EMAIL_RE,
    PHONE_CANDIDATE_RE,
    capture_contact,
    normalize_phone,
)
from app.services.action_workflow import action_workflow_service
from app.services.reply_evidence import action_result_evidence
from app.services.session import session_service


logger = logging.getLogger(__name__)

PHONE_UPDATE_RE = re.compile(
    r"\b(?:đổi|thay|cập\s*nhật|sửa)\b[^\n]{0,50}"
    r"\b(?:số\s*điện\s*thoại|sđt|phone)\b|"
    r"\b(?:số\s*điện\s*thoại|sđt|phone)\b[^\n]{0,30}"
    r"\b(?:mới|khác|đổi|thay|cập\s*nhật|sửa)\b",
    re.IGNORECASE,
)
CONFIRM_RE = re.compile(
    r"^\s*(?:đồng\s*ý|xác\s*nhận|ok(?:ay)?|đúng|có|đổi\s*đi|cập\s*nhật\s*đi)\s*[.!ạ]*\s*$",
    re.IGNORECASE,
)
CANCEL_RE = re.compile(
    r"^\s*(?:hủy|huỷ|không|không\s*đổi|thôi|bỏ\s*qua)\s*[.!ạ]*\s*$",
    re.IGNORECASE,
)
@dataclass(frozen=True)
class IdentityFlowResult:
    handled: bool = False
    intent: str = "customer_identity"
    identity_updated: bool = False
    message_saved: bool = False
    resume_request: Optional[str] = None
    actions: Tuple[Dict[str, Any], ...] = ()
    require_contact_info: bool = False
    missing_fields: Tuple[str, ...] = ()
    action_evidence: Optional[Dict[str, Any]] = None


def is_support_contact_request(message: str) -> bool:
    """Identify requests for Rentzy's public support contact, not customer PII."""
    return is_public_support_contact_request(message)


def _looks_like_contact_payload(message: str) -> bool:
    """Return True for short contact submissions while excluding support questions."""
    if is_support_contact_request(message):
        return False
    phone_match = PHONE_CANDIDATE_RE.search(message or "")
    if not phone_match:
        return False
    remainder = PHONE_CANDIDATE_RE.sub(" ", message or "")
    remainder = EMAIL_RE.sub(" ", remainder)
    if "?" in remainder or re.search(
        r"\b(?:giá|size|kích cỡ|mẫu|sản phẩm|chính sách|cọc|đổi|thuê|tìm|xem|tư vấn|liên hệ)\b",
        remainder, re.IGNORECASE,
    ):
        return False
    remainder = re.sub(r"[^\wÀ-ỹ]+", " ", remainder, flags=re.UNICODE).strip()
    return len(remainder.split()) <= 6


class CustomerIdentityService:
    """Validate and persist customer identity without composing chatbot prose."""

    def process_message(
        self, session_id: str, message: str, *,
        before_contact_confirmed: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> IdentityFlowResult:
        session = session_service.get_session(session_id)
        if session.pending_action and session.pending_action.status == "waiting_for_information":
            if is_public_hotline_request(message) or is_public_zalo_request(message):
                return IdentityFlowResult()
            offered = capture_contact(message, existing_profile=session.user_profile)
            if not offered.profile.get("phone") and not offered.invalid_phone:
                return IdentityFlowResult()
            had_contact = session.has_contact_info
            result = action_workflow_service.resume_with_message(
                session_id, message, before_contact_confirmed=before_contact_confirmed,
            )
            if result is not None:
                session_service.add_message(session_id, role="user", content=message)
                intent = action_workflow_service.intent_for(
                    result.action_name or session.pending_action.name
                )
                current = session_service.get_session(session_id)
                logger.info(
                    "[Identity:PendingActionHandled] Session=%s Action=%s Status=%s",
                    session_id, result.action_name, result.status,
                )
                return IdentityFlowResult(
                    handled=True, intent=intent,
                    identity_updated=not had_contact and current.has_contact_info,
                    message_saved=True, actions=tuple(result.actions),
                    require_contact_info=result.status == "requires_information",
                    action_evidence=action_result_evidence(result.action_name or session.pending_action.name, result),
                )
        if session.has_contact_info:
            return self._process_verified_session(session_id, message)
        return self._process_initial_capture(
            session_id, message, before_contact_confirmed=before_contact_confirmed,
        )

    def _process_initial_capture(
        self, session_id: str, message: str, *,
        before_contact_confirmed: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> IdentityFlowResult:
        session = session_service.get_session(session_id)
        capture_state = dict(session.contact_capture or {})
        partial_profile = dict(capture_state.get("profile") or session.user_profile or {})
        capture_pending = bool(capture_state.get("pending"))
        result = capture_contact(
            message, existing_profile=partial_profile, capture_pending=capture_pending,
        )
        if not capture_pending:
            return IdentityFlowResult()

        session_service.add_message(session_id, role="user", content=message)
        if not result.complete:
            session_service.set_contact_capture(
                session_id, profile=result.profile, pending=True,
                pending_request=capture_state.get("pending_request"),
            )
            logger.info(
                "[Identity:InitialCapture] Session=%s Fields=%s Missing=%s",
                session_id, list(result.detected_fields), list(result.missing_fields),
            )
            return IdentityFlowResult(
                handled=True, intent="require_contact", message_saved=True,
                missing_fields=tuple(result.missing_fields),
            )

        profile = {
            "name": str(result.profile.get("name") or "").strip() or None,
            "phone": str(result.profile["phone"]).strip(),
            "email": result.profile.get("email"),
        }
        if before_contact_confirmed:
            before_contact_confirmed(profile)
        pending_request = capture_state.get("pending_request")
        session_service.set_user_profile(session_id, profile=profile, is_guest=False)
        session_service.clear_contact_capture(session_id)
        logger.info(
            "[Identity:InitialCaptureComplete] Session=%s Phone=%s",
            session_id, mask_phone(profile["phone"]),
        )
        if pending_request:
            return IdentityFlowResult(
                handled=False, identity_updated=True, message_saved=True,
                resume_request=str(pending_request),
            )
        return IdentityFlowResult(
            handled=True, intent="contact_captured",
            identity_updated=True, message_saved=True,
        )

    def _process_verified_session(self, session_id: str, message: str) -> IdentityFlowResult:
        session = session_service.get_session(session_id)
        update_state = dict(session.profile_update or {})

        if update_state and CANCEL_RE.fullmatch(message or ""):
            session_service.add_message(session_id, role="user", content=message)
            session_service.set_profile_update(session_id, {})
            logger.info("[Identity:UpdateCancelled] Session=%s", session_id)
            return IdentityFlowResult(handled=True, intent="contact_update_cancelled", message_saved=True)

        stage = update_state.get("stage")
        if stage == "awaiting_confirmation":
            session_service.add_message(session_id, role="user", content=message)
            if not CONFIRM_RE.fullmatch(message or ""):
                return IdentityFlowResult(handled=True, intent="contact_update_confirmation", message_saved=True)
            try:
                updated = session_service.update_verified_phone(
                    session_id, str(update_state["candidate_value"]),
                )
            except (ValueError, RuntimeError) as exc:
                session_service.set_profile_update(session_id, {})
                logger.warning("[Identity:UpdateConflict] Session=%s Error=%s", session_id, type(exc).__name__)
                return IdentityFlowResult(handled=True, intent="contact_update_failed", message_saved=True)
            logger.info(
                "[Identity:UpdateConfirmed] Session=%s Phone=%s",
                session_id, mask_phone(updated.user_profile.get("phone")),
            )
            return IdentityFlowResult(
                handled=True, intent="contact_updated",
                identity_updated=True, message_saved=True,
            )

        if stage == "awaiting_value" or PHONE_UPDATE_RE.search(message or ""):
            session_service.add_message(session_id, role="user", content=message)
            phone_match = PHONE_CANDIDATE_RE.search(message or "")
            candidate = normalize_phone(phone_match.group(0)) if phone_match else None
            if not candidate:
                session_service.set_profile_update(
                    session_id, {"field": "phone", "stage": "awaiting_value"},
                )
                return IdentityFlowResult(handled=True, intent="contact_update_value", message_saved=True)
            if candidate == str((session.user_profile or {}).get("phone") or ""):
                session_service.set_profile_update(session_id, {})
                return IdentityFlowResult(handled=True, intent="contact_update_unchanged", message_saved=True)
            masked = mask_phone(candidate)
            session_service.set_profile_update(session_id, {
                "field": "phone", "stage": "awaiting_confirmation",
                "candidate_value": candidate, "candidate_masked": masked,
            })
            logger.info("[Identity:UpdateAwaitingConfirmation] Session=%s Phone=%s", session_id, masked)
            return IdentityFlowResult(handled=True, intent="contact_update_confirmation", message_saved=True)

        if _looks_like_contact_payload(message):
            session_service.add_message(session_id, role="user", content=message)
            logger.info("[Identity:LLMBypassed] Session=%s Reason=verified_contact_payload", session_id)
            return IdentityFlowResult(handled=True, intent="contact_ignored", message_saved=True)

        return IdentityFlowResult()


customer_identity_service = CustomerIdentityService()
