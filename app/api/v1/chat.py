from fastapi import APIRouter, HTTPException, status
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ChatInitRequest,
    ChatInitResponse,
    ChatHistoryResponse,
    ChatResetRequest,
    ChatResetResponse,
)
from app.services.session import session_service
from app.services.customer_identity import customer_identity_service
from app.graph.dialogue_graph import dialogue_graph
from app.core.intents import INTENT_CATALOG
from app.core.actions import ActionRequest
from app.services.action_workflow import action_workflow_service
from app.core.pii import (
    mask_phone,
    mask_email,
    redact_pii_for_llm,
    get_safe_user_context,
    generate_named_session_id,
)
import uuid
import re
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["AskMe Conversation AI"])


@router.post("/init", summary="Khởi tạo hoặc khôi phục phiên chat với thông tin khách hàng", response_model=ChatInitResponse)
def init_chat_session(req: ChatInitRequest):
    """
    Endpoint tương thích cho client cũ hoặc luồng khôi phục chủ động:
    - Nếu khách cung cấp SĐT: Tự động tra cứu khôi phục lịch sử chat trong 24h nếu có.
    - Client mới thu thập thông tin trực tiếp trong hội thoại và không tự gọi endpoint này.
    - Lưu trữ an toàn trong Redis nội bộ với TTL 24h.
    """
    try:
        restored = False
        user_profile = None

        if not req.is_guest and req.name and req.phone:
            # 1. Tạo session_id theo Họ Tên & Số điện thoại (Phương án B: {slug_họ_tên}_{sđt})
            named_session_id = generate_named_session_id(req.name, req.phone)

            # Kiểm tra xem session định danh này đã có tin nhắn trong Redis chưa
            existing_named = session_service.get_session(named_session_id)
            if existing_named and len(existing_named.messages) > 0:
                session_id = named_session_id
                restored = True
                logger.info("[Session:Restore] Khôi phục thành công phiên cũ: %s", session_id)
            elif (
                req.session_id
                and req.session_id != named_session_id
                and (req.session_id.startswith("rz_") or req.session_id.startswith("guest_"))
            ):
                # Chỉ migrate nếu phiên trước đó là phiên tạm vãng lai (rz_... hoặc guest_...)
                session_service.migrate_session(req.session_id, named_session_id)
                session_id = named_session_id
            else:
                session_id = named_session_id

            user_profile = {
                "name": req.name.strip(),
                "phone": req.phone.strip(),
                "email": req.email.strip() if req.email else None
            }
        else:
            # Khách vãng lai (Guest Mode)
            session_id = req.session_id or f"guest_{uuid.uuid4().hex[:8]}_{int(uuid.uuid1().time)}"

        session = session_service.set_user_profile(
            session_id=session_id,
            profile=user_profile,
            is_guest=req.is_guest
        )

        return ChatInitResponse(
            session_id=session.session_id,
            is_guest=session.is_guest,
            has_contact_info=session.has_contact_info,
            user_name=user_profile.get("name") if user_profile else None,
            masked_phone=mask_phone(user_profile.get("phone")) if user_profile else None,
            chat_history=session.messages,
            restored_from_history=restored
        )

    except Exception as e:
        logger.error(f"Lỗi khởi tạo phiên chat: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khởi tạo phiên chat: {str(e)}"
        )


@router.get("/history/{session_id}", summary="Tải lại lịch sử hội thoại trong 24h", response_model=ChatHistoryResponse)
def get_chat_history(session_id: str):
    """
    Tải lại toàn bộ tin nhắn của phiên làm việc từ Redis (nếu chưa quá 24h):
    - Dùng khi khách F5 hoặc quay lại trang web.
    """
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
            chat_history=session.messages
        )
    except Exception as e:
        logger.error(f"Lỗi lấy lịch sử chat: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi lấy lịch sử: {str(e)}"
        )


@router.post("/reset", summary="Làm mới (xóa trắng) phiên hội thoại trong Redis", response_model=ChatResetResponse)
def reset_chat_session(req: ChatResetRequest):
    """
    Xóa sạch hoàn toàn lịch sử tin nhắn của session trong Redis để bắt đầu cuộc trò chuyện mới tinh.
    """
    try:
        session_service.clear_session(req.session_id)
        return ChatResetResponse(
            success=True,
            session_id=req.session_id,
            message=f"Đã làm mới phiên chat {req.session_id} thành công."
        )
    except Exception as e:
        logger.error(f"Lỗi khi làm mới phiên chat {req.session_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi làm mới phiên chat: {str(e)}"
        )


@router.post("", summary="Gửi tin nhắn hội thoại với AskMe AI (LangGraph + Gemini Flash Lite)", response_model=ChatResponse)
def chat_with_askme(req: ChatRequest):
    """
    API tiếp nhận câu hỏi hội thoại tự nhiên của khách hàng:
    - Lưu và duy trì lịch sử phiên chat theo `session_id` qua Redis.
    - Bảo mật PII: Tự động mask SĐT/Email trước khi gửi cho LLM.
    - Tin nhắn tự do qua LLM; client_action rõ nghĩa đi thẳng vào backend Action Workflow.
    - Backend quản lý pending action và xác thực dữ liệu khách hàng trước khi thực thi.
    """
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
        identity_updated = False
        reply_prefix = ""
        message_for_agent = message
        user_message_saved = False

        # Backend owns all identity state. Client profile data is intentionally
        # ignored on normal chat requests and retained only for API compatibility.
        identity_flow = customer_identity_service.process_message(active_session_id, message)
        identity_updated = identity_flow.identity_updated
        user_message_saved = identity_flow.message_saved
        if identity_flow.handled:
            current = session_service.get_session(active_session_id)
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
        safe_message = redact_pii_for_llm(message_for_agent)

        # 6. Chạy LangGraph StateGraph Execution
        state_input = {
            "session_id": active_session_id,
            "message": safe_message
        }
        
        graph_output = dialogue_graph.invoke(state_input)

        intent_code = graph_output.get("intent", "out_of_scope")
        intent_info = INTENT_CATALOG.get(intent_code, {})
        intent_title = intent_info.get("title", "Khác")
        reply = reply_prefix + graph_output.get("reply_message", "Rentzy xin chào Nàng! Nàng cần hỗ trợ gì ạ?")

        # 7. Ghi tin nhắn assistant vào Session Store và cập nhật current_intent
        session_service.add_message(active_session_id, role="assistant", content=reply, intent=intent_code)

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
        )


    except Exception as e:
        logger.error(f"Lỗi khi xử lý hội thoại chat: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi xử lý hệ thống AskMe: {str(e)}"
        )
