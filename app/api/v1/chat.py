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
from app.services.session import session_service
from app.services.customer_identity import customer_identity_service
from app.graph.dialogue_graph import dialogue_graph
from app.core.intents import INTENT_CATALOG
from app.core.actions import ActionRequest
from app.core.auth import issue_session_token, require_session_access, revoke_session_token, validate_session_token
from app.core.config import settings
from app.services.action_workflow import action_workflow_service
from app.services.consultation_export import enqueue_contact, enqueue_update, has_visual_search
from app.services.contact_capture import capture_contact
from app.core.pii import (
    mask_phone,
    mask_email,
)
from app.services.llm_prompt import redact_profile_values, reply_rejection_reason, trusted_product_urls
import uuid
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["AskMe Conversation AI"])

CONTACT_CONFIRMATION_MESSAGE = (
    "Cảm ơn bạn đã cung cấp thông tin. Thông tin của bạn đã được ghi nhận. "
    "Bộ phận chăm sóc khách hàng sẽ liên hệ lại với bạn sớm nhất có thể."
)


def _record_contact_confirmation(session_id: str) -> None:
    """Keep the contact handoff visible when the website chat is restored."""
    session_service.add_message(session_id, role="user", content="[Khách đã cung cấp thông tin liên hệ]")
    session_service.add_message(
        session_id, role="assistant", content=CONTACT_CONFIRMATION_MESSAGE, intent="contact_captured"
    )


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
        if session_service.get_session(req.session_id).has_contact_info and has_visual_search(req.session_id):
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
        raise HTTPException(status_code=401, detail="Session token không hợp lệ hoặc đã hết hạn.")
    if not has_visual_search(req.session_id):
        raise HTTPException(status_code=409, detail="Hãy gửi ảnh trang phục trước khi để lại thông tin.")
    current = session_service.get_session(req.session_id)
    if current.has_contact_info and (current.user_profile or {}).get("phone") != req.phone:
        raise HTTPException(status_code=409, detail="Số liên hệ đã được ghi nhận; vui lòng dùng luồng đổi số trong chat.")
    profile = {"phone": req.phone, "name": req.name, "email": req.email}
    try:
        enqueue_contact(req.session_id, **profile)
        session_service.set_user_profile(req.session_id, profile, is_guest=False)
        _record_contact_confirmation(req.session_id)
    except Exception:
        logger.exception("[ConsultationExport:ContactFailed] Session=%s", req.session_id)
        raise HTTPException(status_code=503, detail="Chưa thể ghi nhận thông tin. Vui lòng thử lại.")
    try:
        enqueue_update(req.session_id)
    except Exception:
        logger.exception("[ConsultationExport:ContactUpdateEnqueueFailed] Session=%s", req.session_id)
    return ChatContactResponse(masked_phone=mask_phone(req.phone), reply_message=CONTACT_CONFIRMATION_MESSAGE)


def _capture_offered_contact(session_id: str, message: str, token: str | None) -> bool:
    """Only a short standalone contact reply may bypass the normal conversation."""
    session = session_service.get_session(session_id)
    if not isinstance(token, str) or not validate_session_token(session_id, token):
        return False
    if not session.contact_invited or session.has_contact_info or not has_visual_search(session_id):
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
            session_service.add_message(
                active_session_id,
                role="assistant",
                content=action_result.reply_message,
                intent=intent_code,
            )
            try:
                enqueue_update(active_session_id)
            except Exception:
                logger.exception("[ConsultationExport:ActionEnqueueFailed] Session=%s", active_session_id)
            intent_info = INTENT_CATALOG.get(intent_code, {})
            logger.info(
                "[Chat:UIAction] Session=%s Action=%s Status=%s ZeroLLM=True",
                active_session_id,
                req.client_action,
                action_result.status,
            )
            return ChatResponse(
                session_id=active_session_id,
                intent=intent_code,
                intent_title=intent_info.get("title", "Thao tác nhanh"),
                confidence=1.0,
                reply_message=action_result.reply_message,
                actions=action_result.actions,
                handled_by="action_workflow",
                require_contact_info=action_result.status == "requires_information",
                has_contact_info=session_service.get_session(active_session_id).has_contact_info,
            )

        message = req.message or ""
        if _capture_offered_contact(active_session_id, message, x_rentzy_session_token):
            _record_contact_confirmation(active_session_id)
            enqueue_update(active_session_id)
            return ChatResponse(session_id=active_session_id, intent="support", intent_title="Thông tin liên hệ",
                                confidence=1.0, reply_message=CONTACT_CONFIRMATION_MESSAGE,
                                has_contact_info=True, identity_updated=True)
        identity_updated = False
        reply_prefix = ""
        message_for_agent = message
        user_message_saved = False

        # Backend owns all identity state. Client profile data is intentionally
        # ignored on normal chat requests and retained only for API compatibility.
        def queue_contact_before_confirmation(profile: dict) -> None:
            if not (has_visual_search(active_session_id)
                    and isinstance(x_rentzy_session_token, str)
                    and validate_session_token(active_session_id, x_rentzy_session_token)):
                return
            try:
                enqueue_contact(
                    active_session_id, phone=profile["phone"],
                    name=profile.get("name"), email=profile.get("email"),
                )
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
            if current.has_contact_info:
                try:
                    enqueue_update(active_session_id)
                except Exception:
                    logger.exception("[ConsultationExport:IdentityUpdateFailed] Session=%s", active_session_id)
            return ChatResponse(
                session_id=active_session_id,
                intent=identity_flow.intent,
                intent_title="Thông tin liên hệ",
                confidence=1.0,
                reply_message=identity_flow.reply,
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
            reply_prefix = identity_flow.confirmation_prefix

        # 4. Ghi tin nhắn user nếu chưa được contact capture lưu trước đó.
        if not user_message_saved:
            session_service.add_message(active_session_id, role="user", content=message)

        # 5. Không đưa PII thô vào LLM.
        current_profile = session_service.get_session(active_session_id).user_profile
        safe_message = redact_profile_values(message_for_agent, current_profile)

        # 6. Chạy LangGraph StateGraph Execution
        state_input = {
            "session_id": active_session_id,
            "message": safe_message
        }
        
        graph_output = dialogue_graph.invoke(state_input)
        session_service.record_asked_products(
            active_session_id,
            graph_output.get("referenced_products") or [],
            action_name=graph_output.get("action_name"),
            sub_intent=graph_output.get("sub_intent"),
        )

        intent_code = graph_output.get("intent", "out_of_scope")
        intent_info = INTENT_CATALOG.get(intent_code, {})
        intent_title = intent_info.get("title", "Khác")
        reply = reply_prefix + graph_output.get("reply_message", "Rentzy xin chào Nàng! Nàng cần hỗ trợ gì ạ?")
        if graph_output.get("handled_by") in {
            "product_agent", "overview_agent", "support_agent", "general_knowledge_agent",
        }:
            allowed_urls = trusted_product_urls([
                *(graph_output.get("referenced_products") or []),
                *(graph_output.get("products") or []),
                *(graph_output.get("recommendation_products") or []),
            ])
            rejection = reply_rejection_reason(reply, profile=current_profile, allowed_urls=allowed_urls)
            if rejection:
                logger.warning("[Chat:ReplyGuard] fallback=%s", rejection)
                reply = "Dạ mình chưa thể xác nhận câu trả lời này. Nàng vui lòng hỏi lại giúp mình ạ."

        # 7. Ghi tin nhắn assistant vào Session Store và cập nhật current_intent
        session_service.add_message(active_session_id, role="assistant", content=reply, intent=intent_code)
        try:
            enqueue_update(active_session_id)
        except Exception:
            logger.exception("[ConsultationExport:ChatEnqueueFailed] Session=%s", active_session_id)

        handled_by = graph_output.get("handled_by", "supervisor")
        actions = list(graph_output.get("actions") or [])
        logger.info(
            "[Supervisor:Outbound] Hoàn tất | Handled By: [%s] | Reply Length: %d chars\n"
            "============================================================",
            handled_by,
            len(reply),
        )

        return ChatResponse(
            session_id=active_session_id,
            intent=intent_code,
            intent_title=intent_title,
            confidence=round(float(graph_output.get("confidence", 1.0)), 2),
            reply_message=reply,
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
    except Exception as e:
        logger.error("[Chat] processing_error type=%s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Hệ thống AskMe tạm thời không xử lý được yêu cầu."
        )
