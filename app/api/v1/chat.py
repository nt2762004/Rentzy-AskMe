from fastapi import APIRouter, Header, HTTPException, status
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ChatInitRequest,
    ChatInitResponse,
    ChatHistoryResponse,
    ChatResetRequest,
    ChatResetResponse,
    ChatSessionResponse,
    ChatContactRequest,
    ChatContactResponse,
)
from app.services.session import SessionStoreUnavailable, session_service
from app.core.session_errors import SessionError, SessionInvalid
from app.services.customer_identity import customer_identity_service
from app.graph.dialogue_graph import dialogue_graph
from app.core.intents import INTENT_CATALOG
from app.core.actions import ActionRequest
from app.core.auth import issue_session_token, require_session_access, revoke_session_token, validate_session_token
from app.core.config import settings
from app.core.observability import log_agent_event, record_failure, set_trace_session
from app.services.action_workflow import action_workflow_service
from app.services.consultation_export import can_capture_consultation, enqueue_contact, enqueue_update
from app.services.contact_capture import capture_contact
from app.core.pii import (
    mask_phone,
    mask_email,
)
from app.services.llm_prompt import redact_profile_values
from app.services.turn_orchestrator import run_turn_tasks
from app.services.reply_evidence import action_result_evidence, contact_recorded_evidence
from app.services.reply_writer import ReplyWriterError, safe_reply_fallback, write_reply
import uuid
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["AskMe Conversation AI"])

def _record_contact_confirmation(session_id: str, reply: str) -> None:
    """Keep the contact handoff visible when the website chat is restored."""
    session_service.add_message(session_id, role="user", content="[Khách đã cung cấp thông tin liên hệ]")
    if reply:
        session_service.add_message(
            session_id, role="assistant", content=reply, intent="contact_captured"
        )


def _replace_last_assistant_reply(session_id: str, reply: str, intent: str) -> None:
    session = session_service.get_session(session_id)
    if session.messages and session.messages[-1].role == "assistant":
        if reply:
            session.messages[-1].content = reply
        else:
            session.messages.pop()
        session_service.save_session(session)
    elif reply:
        session_service.add_message(session_id, role="assistant", content=reply, intent=intent)


def _reply_contract(reply: object, error: str | None) -> tuple[str, str | None]:
    clean_reply = str(reply or "").strip()
    if clean_reply:
        return clean_reply, error
    record_failure("reply_writer", "empty_or_missing_reply")
    return safe_reply_fallback(), error or "reply_generation_failed"


def _try_write_reply(question: str, evidence: list[dict], *, agent: str, profile=None) -> tuple[str, str | None]:
    try:
        return _reply_contract(write_reply(question, evidence, agent=agent, profile=profile), None)
    except ReplyWriterError as exc:
        return safe_reply_fallback(), exc.code
    except SessionError:
        raise
    except Exception as exc:
        logger.error("[Chat:ReplyError] type=%s", type(exc).__name__)
        record_failure("reply_writer", "unexpected_error")
        return safe_reply_fallback(), "reply_generation_failed"


def _create_session(*, profile=None, is_guest=True) -> ChatInitResponse:
    session_id = f"chat_{uuid.uuid4().hex}"
    session = session_service.set_user_profile(session_id, profile=profile, is_guest=is_guest)
    return ChatInitResponse(
        session_id=session_id,
        session_token=issue_session_token(session_id),
        expires_in=settings.REDIS_TTL,
        is_guest=session.is_guest,
        has_contact_info=session.has_contact_info,
        user_name=(profile or {}).get("name"),
        masked_phone=mask_phone((profile or {}).get("phone")),
        chat_history=[],
        restored_from_history=False,
    )


@router.post("/session", response_model=ChatSessionResponse, summary="Create a secure chat session")
def create_chat_session():
    created = _create_session()
    return ChatSessionResponse(
        session_id=created.session_id,
        session_token=created.session_token,
        expires_in=created.expires_in,
    )


@router.post("/init", summary="Khởi tạo hoặc khôi phục phiên chat với thông tin khách hàng", response_model=ChatInitResponse)
def init_chat_session(req: ChatInitRequest):
    profile = None
    if not req.is_guest and req.phone:
        profile = {
            "name": req.name.strip() if req.name else None,
            "phone": req.phone.strip(),
            "email": req.email.strip() if req.email else None,
        }
    return _create_session(profile=profile, is_guest=req.is_guest or profile is None)

@router.get("/history/{session_id}", summary="Tải lại lịch sử hội thoại trong 24h", response_model=ChatHistoryResponse)
def get_chat_history(
    session_id: str,
    x_rentzy_session_token: str | None = Header(default=None, alias="X-Rentzy-Session-Token"),
):
    """
    Tải lại toàn bộ tin nhắn của phiên làm việc từ Redis (nếu chưa quá 24h):
    - Dùng khi khách F5 hoặc quay lại trang web.
    """
    require_session_access(session_id, x_rentzy_session_token)
    try:
        session = session_service.get_session(session_id)
        is_active = len(session.messages) > 0 or session.has_contact_info or session.is_guest

        safe_profile = None
        if session.user_profile:
            safe_profile = {
                "name": session.user_profile.get("name"),
                "masked_phone": mask_phone(session.user_profile.get("phone")),
                "masked_email": mask_email(session.user_profile.get("email")),
            }

        return ChatHistoryResponse(
            session_id=session_id,
            is_active=is_active,
            has_contact_info=session.has_contact_info,
            user_profile=safe_profile,
            chat_history=session.messages,
            contact_invited=session.contact_invited,
        )
    except SessionError:
        raise
    except Exception as e:
        logger.error("[ChatHistory] error_type=%s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Không thể tải lịch sử chat lúc này."
        )


@router.post("/reset", summary="Làm mới (xóa trắng) phiên hội thoại trong Redis", response_model=ChatResetResponse)
def reset_chat_session(
    req: ChatResetRequest,
    x_rentzy_session_token: str | None = Header(default=None, alias="X-Rentzy-Session-Token"),
):
    """
    Xóa sạch hoàn toàn lịch sử tin nhắn của session trong Redis để bắt đầu cuộc trò chuyện mới tinh.
    """
    require_session_access(req.session_id, x_rentzy_session_token)
    try:
        if session_service.get_session(req.session_id).has_contact_info and can_capture_consultation(req.session_id):
            enqueue_update(req.session_id, final=True)
        session_service.clear_session(req.session_id)
        revoke_session_token(x_rentzy_session_token)
        created = _create_session()
        return ChatResetResponse(
            success=True,
            session_id=created.session_id,
            session_token=created.session_token,
            expires_in=created.expires_in,
            message=f"Đã làm mới phiên chat {req.session_id} thành công."
        )
    except SessionError:
        raise
    except Exception as e:
        logger.error("[ChatReset] error_type=%s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Không thể làm mới phiên chat lúc này."
        )


@router.post("/contact", response_model=ChatContactResponse)
def submit_visual_contact(
    req: ChatContactRequest,
    x_rentzy_session_token: str | None = Header(default=None, alias="X-Rentzy-Session-Token"),
):
    require_session_access(req.session_id, x_rentzy_session_token)
    if not validate_session_token(req.session_id, x_rentzy_session_token):
        raise SessionInvalid()
    try:
        capture_allowed = can_capture_consultation(req.session_id)
        current = session_service.get_session(req.session_id)
    except SessionStoreUnavailable as exc:
        logger.warning("[ConsultationExport:SessionUnavailable] Session=%s stage=eligibility", req.session_id)
        raise SessionStoreUnavailable() from exc
    if not capture_allowed:
        logger.info("[ConsultationExport:ContactRejected] Session=%s reason=consultation_not_authorized", req.session_id)
        raise HTTPException(status_code=409, detail="Phiên chưa có yêu cầu tư vấn được xác nhận.")
    if current.has_contact_info and (current.user_profile or {}).get("phone") != req.phone:
        raise HTTPException(status_code=409, detail="Số liên hệ đã được ghi nhận; vui lòng dùng luồng đổi số trong chat.")
    profile = {"phone": req.phone, "name": req.name, "email": req.email}
    try:
        enqueue_contact(req.session_id, **profile)
    except SessionStoreUnavailable as exc:
        logger.warning("[ConsultationExport:SessionUnavailable] Session=%s stage=snapshot", req.session_id)
        raise SessionStoreUnavailable() from exc
    except SessionError:
        raise
    except Exception as exc:
        logger.error(
            "[ConsultationExport:ContactEnqueueFailed] Session=%s type=%s sqlstate=%s",
            req.session_id, type(exc).__name__,
            getattr(getattr(exc, "orig", None), "pgcode", None),
        )
        raise HTTPException(
            status_code=503,
            detail="Dịch vụ ghi nhận tư vấn đang tạm thời không sẵn sàng. Vui lòng thử lại.",
        ) from exc
    try:
        session_service.set_user_profile(req.session_id, profile, is_guest=False)
        session_service.mark_consultation_requested(req.session_id)
        pending = session_service.get_session(req.session_id).pending_action
        if pending and pending.name == "request_consultation":
            session_service.set_pending_action(req.session_id, None)
        session_service.add_message(req.session_id, role="user", content="[Khách đã cung cấp thông tin liên hệ]")
    except SessionError:
        raise
    except Exception as exc:
        logger.error("[ConsultationExport:ContactSessionFailed] Session=%s type=%s", req.session_id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Thông tin đã được tiếp nhận nhưng phiên chat chưa cập nhật được. Vui lòng thử lại.") from exc
    try:
        enqueue_update(req.session_id)
    except SessionError:
        raise
    except Exception:
        logger.exception("[ConsultationExport:ContactUpdateEnqueueFailed] Session=%s", req.session_id)
    reply, reply_error = _try_write_reply(
        "Khách đã cung cấp thông tin liên hệ",
        [contact_recorded_evidence(mask_phone(req.phone))],
        agent="support",
        profile=session_service.get_session(req.session_id).user_profile,
    )
    reply, reply_error = _reply_contract(reply, reply_error)
    if reply:
        session_service.add_message(req.session_id, role="assistant", content=reply, intent="contact_captured")
    return ChatContactResponse(masked_phone=mask_phone(req.phone), reply_message=reply, reply_error=reply_error)


def _capture_offered_contact(session_id: str, message: str, token: str | None) -> bool:
    """Only a short standalone contact reply may bypass the normal conversation."""
    session = session_service.get_session(session_id)
    if not isinstance(token, str) or not validate_session_token(session_id, token):
        return False
    if not session.contact_invited or session.has_contact_info or not can_capture_consultation(session_id):
        return False
    if len(message) > 120 or "?" in message or any(
        token in message.lower() for token in ("size", "giá", "còn", "thuê", "mẫu", "váy", "đầm")
    ):
        return False
    captured = capture_contact(message)
    if not captured.profile.get("phone"):
        return False
    profile = captured.profile
    enqueue_contact(session_id, phone=profile["phone"], name=profile.get("name"), email=profile.get("email"))
    session_service.set_user_profile(session_id, profile, is_guest=False)
    session_service.mark_consultation_requested(session_id)
    return True


@router.post("", summary="Gửi tin nhắn hội thoại với AskMe AI (LangGraph + Gemini Flash Lite)", response_model=ChatResponse)
def chat_with_askme(
    req: ChatRequest,
    x_rentzy_session_token: str | None = Header(default=None, alias="X-Rentzy-Session-Token"),
):
    """
    API tiếp nhận câu hỏi hội thoại tự nhiên của khách hàng:
    - Lưu và duy trì lịch sử phiên chat theo `session_id` qua Redis.
    - Bảo mật PII: Tự động mask SĐT/Email trước khi gửi cho LLM.
    - Tin nhắn tự do qua LLM; client_action rõ nghĩa đi thẳng vào backend Action Workflow.
    - Backend quản lý pending action và xác thực dữ liệu khách hàng trước khi thực thi.
    """
    set_trace_session(req.session_id)
    log_agent_event(
        logger, "inbound", "chat_request_received",
        message_chars=len(req.message or ""),
        source="ui_action" if req.client_action else "message",
    )
    require_session_access(req.session_id, x_rentzy_session_token)
    try:
        active_session_id = req.session_id
        if req.client_action:
            display_text = action_workflow_service.display_text_for(req.client_action)
            session_service.add_message(
                active_session_id,
                role="user",
                content=display_text,
            )
            action_result = action_workflow_service.execute(
                active_session_id,
                ActionRequest(
                    name=req.client_action,
                    source="ui",
                    confidence=1.0,
                ),
            )
            intent_code = action_workflow_service.intent_for(req.client_action)
            current_profile = session_service.get_session(active_session_id).user_profile
            action_reply, reply_error = _try_write_reply(display_text, [
                action_result_evidence(req.client_action, action_result)
            ], agent=intent_code if intent_code in {"product", "overview", "support", "booking"} else "general",
                profile=current_profile)
            action_reply, reply_error = _reply_contract(action_reply, reply_error)
            if action_reply:
                session_service.add_message(active_session_id, role="assistant", content=action_reply, intent=intent_code)
            try:
                enqueue_update(active_session_id)
            except SessionError:
                raise
            except Exception:
                logger.exception("[ConsultationExport:ActionEnqueueFailed] Session=%s", active_session_id)
            intent_info = INTENT_CATALOG.get(intent_code, {})
            log_agent_event(
                logger, "outbound", "ui_action_completed",
                tool=req.client_action, result_status=action_result.status,
                reply_chars=len(action_reply), agent="action_workflow",
            )
            return ChatResponse(
                session_id=active_session_id,
                intent=intent_code,
                intent_title=intent_info.get("title", "Thao tác nhanh"),
                confidence=1.0,
                reply_message=action_reply,
                reply_error=reply_error,
                actions=action_result.actions,
                handled_by="action_workflow",
                require_contact_info=action_result.status == "requires_information",
                has_contact_info=session_service.get_session(active_session_id).has_contact_info,
            )

        message = req.message or ""
        if _capture_offered_contact(active_session_id, message, x_rentzy_session_token):
            current = session_service.get_session(active_session_id)
            reply, reply_error = _try_write_reply(
                message,
                [contact_recorded_evidence(mask_phone((current.user_profile or {}).get("phone")))],
                agent="support",
                profile=current.user_profile,
            )
            reply, reply_error = _reply_contract(reply, reply_error)
            _record_contact_confirmation(active_session_id, reply)
            enqueue_update(active_session_id)
            log_agent_event(
                logger, "outbound", "contact_capture_completed",
                intent="support", agent="support", reply_chars=len(reply),
                result_status="success",
            )
            return ChatResponse(session_id=active_session_id, intent="support", intent_title="Thông tin liên hệ",
                                confidence=1.0, reply_message=reply, reply_error=reply_error,
                                has_contact_info=True, identity_updated=True)
        identity_updated = False
        message_for_agent = message
        user_message_saved = False

        # Backend owns all identity state. Client profile data is intentionally
        # ignored on normal chat requests and retained only for API compatibility.
        def queue_contact_before_confirmation(profile: dict) -> None:
            if not (can_capture_consultation(active_session_id)
                    and isinstance(x_rentzy_session_token, str)
                    and validate_session_token(active_session_id, x_rentzy_session_token)):
                return
            try:
                enqueue_contact(
                    active_session_id, phone=profile["phone"],
                    name=profile.get("name"), email=profile.get("email"),
                )
                session_service.mark_consultation_requested(active_session_id)
            except SessionError:
                raise
            except Exception as exc:
                logger.exception("[ConsultationExport:IdentityEnqueueFailed] Session=%s", active_session_id)
                raise HTTPException(status_code=503, detail="Chưa thể ghi nhận thông tin tư vấn. Vui lòng thử lại.") from exc

        identity_flow = customer_identity_service.process_message(
            active_session_id, message,
            before_contact_confirmed=queue_contact_before_confirmation,
        )
        identity_updated = identity_flow.identity_updated
        user_message_saved = identity_flow.message_saved
        if identity_flow.handled:
            current = session_service.get_session(active_session_id)
            identity_evidence = {
                "kind": "identity_result", "status": identity_flow.intent,
                "identity_updated": identity_flow.identity_updated,
                "contact_verified": current.has_contact_info,
                "masked_phone": mask_phone((current.user_profile or {}).get("phone")),
                "candidate_masked": (current.profile_update or {}).get("candidate_masked"),
                "phone_format": "10 số, bắt đầu bằng 0",
                "required_choices": ["Đồng ý", "Hủy"] if identity_flow.intent == "contact_update_confirmation" else [],
                "available_actions": list(identity_flow.actions),
                "missing_fields": list(identity_flow.missing_fields),
            }
            if identity_flow.intent == "contact_captured" and current.consultation_requested:
                identity_evidence.update(contact_recorded_evidence(
                    mask_phone((current.user_profile or {}).get("phone"))
                ))
            identity_evidence["kind"] = "identity_confirmation" if identity_evidence["required_choices"] else "identity_result"
            evidence = [identity_evidence]
            if identity_flow.action_evidence:
                evidence.append(identity_flow.action_evidence)
            identity_reply, reply_error = _try_write_reply(message, evidence, agent="support", profile=current.user_profile)
            identity_reply, reply_error = _reply_contract(identity_reply, reply_error)
            if identity_flow.message_saved:
                _replace_last_assistant_reply(active_session_id, identity_reply, identity_flow.intent)
            if current.has_contact_info:
                try:
                    enqueue_update(active_session_id)
                except SessionError:
                    raise
                except Exception:
                    logger.exception("[ConsultationExport:IdentityUpdateFailed] Session=%s", active_session_id)
            log_agent_event(
                logger, "outbound", "identity_flow_completed",
                intent=identity_flow.intent,
                agent=("action_workflow" if current.pending_action else "customer_identity_service"),
                reply_chars=len(identity_reply),
                result_status="success",
            )
            return ChatResponse(
                session_id=active_session_id,
                intent=identity_flow.intent,
                intent_title="Thông tin liên hệ",
                confidence=1.0,
                reply_message=identity_reply,
                reply_error=reply_error,
                actions=list(identity_flow.actions),
                require_contact_info=identity_flow.require_contact_info,
                has_contact_info=current.has_contact_info,
                identity_updated=identity_flow.identity_updated,
                handled_by=(
                    "action_workflow"
                    if current.pending_action else "customer_identity_service"
                ),
            )
        if identity_flow.resume_request:
            message_for_agent = identity_flow.resume_request

        # 4. Ghi từng tin nhắn user theo đúng thứ tự burst nếu chưa được contact capture lưu trước đó.
        burst_list = list(req.burst_messages or [])
        if not user_message_saved:
            for user_part in (burst_list if burst_list else ([message] if message else [])):
                session_service.add_message(active_session_id, role="user", content=user_part)

        # 5. Không đưa PII thô vào LLM.
        current_profile = session_service.get_session(active_session_id).user_profile
        safe_message = redact_profile_values(message_for_agent, current_profile)

        # 6. Chạy LangGraph StateGraph Execution
        graph_output = run_turn_tasks(
            active_session_id, safe_message, dialogue_graph.invoke,
            profile=current_profile,
            record_asked=session_service.record_asked_products,
            extra_evidence=[contact_recorded_evidence()] if identity_flow.resume_request else None,
        )

        intent_code = graph_output.get("intent", "out_of_scope")
        intent_info = INTENT_CATALOG.get(intent_code, {})
        intent_title = intent_info.get("title", "Khác")
        reply = str(graph_output.get("reply_message") or "").strip()
        reply_error = graph_output.get("reply_error")
        if not reply:
            reply = safe_reply_fallback()
            reply_error = reply_error or "reply_generation_failed"
            record_failure("reply_writer", "empty_or_missing_reply")
        raw_segments = graph_output.get("reply_segments") or []
        reply_segments = [str(seg).strip() for seg in raw_segments if str(seg or "").strip()]
        if not reply_segments and reply:
            reply_segments = [reply]
        reply_segment_attachments = graph_output.get("reply_segment_attachments")
        if not reply_segment_attachments and reply_segments:
            from app.services.reply_writer import map_segment_attachments

            reply_segment_attachments = map_segment_attachments(
                reply_segments,
                ["general"] * len(reply_segments),
                has_products=bool(graph_output.get("products") or graph_output.get("recommendation_products")),
                has_sources=bool(graph_output.get("sources")),
                has_actions=bool(graph_output.get("actions")),
                has_options=bool(graph_output.get("suggested_options")),
                require_contact=bool(graph_output.get("require_contact_info", False)),
            )
        # 7. Ghi tin nhắn assistant vào Session Store và cập nhật current_intent
        if reply:
            session_service.add_message(
                active_session_id,
                role="assistant",
                content=reply,
                intent=intent_code,
                segments=reply_segments or None,
            )
        try:
            enqueue_update(active_session_id)
        except SessionError:
            raise
        except Exception:
            logger.exception("[ConsultationExport:ChatEnqueueFailed] Session=%s", active_session_id)

        handled_by = graph_output.get("handled_by", "supervisor")
        actions = list(graph_output.get("actions") or [])
        log_agent_event(
            logger, "outbound", "chat_response_ready",
            agent=handled_by, intent=intent_code,
            reply_chars=len(reply), result_status="failed" if reply_error else "success",
        )

        return ChatResponse(
            session_id=active_session_id,
            intent=intent_code,
            intent_title=intent_title,
            confidence=round(float(graph_output.get("confidence", 1.0)), 2),
            reply_message=reply,
            reply_segments=reply_segments or None,
            reply_segment_attachments=reply_segment_attachments,
            reply_error=reply_error,
            visual_result_type=graph_output.get("visual_result_type"),
            need_clarification=bool(graph_output.get("need_clarification", False)),
            suggest_sales=bool(graph_output.get("suggest_sales", False)),
            suggested_options=graph_output.get("suggested_options"),
            sources=graph_output.get("sources"),
            products=graph_output.get("products"),
            recommendation_products=graph_output.get("recommendation_products"),
            actions=actions,
            handled_by=handled_by,
            require_contact_info=bool(graph_output.get("require_contact_info", False)),
            has_contact_info=session_service.get_session(active_session_id).has_contact_info,
            identity_updated=identity_updated,
            offer_contact=bool(graph_output.get("offer_contact", False)),
        )


    except HTTPException:
        raise
    except SessionError:
        raise
    except Exception as e:
        logger.error("[Chat] processing_error type=%s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Hệ thống AskMe tạm thời không xử lý được yêu cầu."
        )
