from fastapi import APIRouter, HTTPException, status
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ChatInitRequest,
    ChatInitResponse,
    ChatHistoryResponse,
)
from app.services.session import session_service
from app.graph.dialogue_graph import dialogue_graph
from app.core.intents import INTENT_CATALOG
from app.core.pii import mask_phone, mask_email, mask_pii_in_text, get_safe_user_context
import uuid
import re
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["AskMe Conversation AI"])


@router.post("/init", summary="Khởi tạo hoặc khôi phục phiên chat với thông tin khách hàng", response_model=ChatInitResponse)
def init_chat_session(req: ChatInitRequest):
    """
    Tiếp nhận thông tin Onboarding Form từ Chat Widget:
    - Nếu khách cung cấp SĐT: Tự động tra cứu khôi phục lịch sử chat trong 24h nếu có.
    - Nếu khách bấm 'Bỏ qua': Đánh dấu phiên là Guest Mode.
    - Lưu trữ an toàn trong Redis nội bộ với TTL 24h.
    """
    try:
        session_id = req.session_id or f"rz_{uuid.uuid4().hex[:10]}_{int(uuid.uuid1().time)}"
        restored = False

        # 1. Nếu khách nhập số điện thoại, kiểm tra xem có phiên cũ còn hạn trong 24h không
        if req.phone and not req.is_guest:
            existing_session = session_service.get_session_by_phone(req.phone)
            if existing_session and len(existing_session.messages) > 0:
                session_id = existing_session.session_id
                restored = True
                logger.info("[Session:Restore] Khôi phục thành công phiên cũ cho SĐT: %s (Session ID: %s)", mask_phone(req.phone), session_id)

        # 2. Cập nhật User Profile vào Session
        user_profile = None
        if not req.is_guest and req.name and req.phone:
            user_profile = {
                "name": req.name.strip(),
                "phone": req.phone.strip(),
                "email": req.email.strip() if req.email else None
            }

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


@router.post("", summary="Gửi tin nhắn hội thoại với AskMe AI (LangGraph + Gemini Flash Lite)", response_model=ChatResponse)
def chat_with_askme(req: ChatRequest):
    """
    API tiếp nhận câu hỏi hội thoại tự nhiên của khách hàng:
    - Lưu và duy trì lịch sử phiên chat theo `session_id` qua Redis.
    - Bảo mật PII: Tự động mask SĐT/Email trước khi gửi cho LLM.
    - Áp dụng Lazy Gate: Nếu là khách vãng lai (guest) mà thực hiện giữ đồ/đặt lịch/gặp CSKH -> Bắt buộc yêu cầu thông tin.
    """
    try:
        # 1. Cập nhật profile nếu client gửi kèm
        if req.user_profile and req.user_profile.phone and req.user_profile.name:
            session_service.set_user_profile(
                req.session_id,
                profile=req.user_profile.model_dump(),
                is_guest=False
            )

        session = session_service.get_session(req.session_id)

        # 2. Cơ chế Lazy Gate: Chặn khách vãng lai khi thực hiện tác vụ cần định danh
        msg_lower = req.message.lower()
        needs_identity_keywords = [
            "giữ đồ", "giữ mẫu", "giữ váy", "giữ đầm", "đặt lịch", "đặt thuê",
            "thuê mẫu này", "tôi muốn thuê", "gặp nhân viên", "gặp tư vấn", "gọi lại cho tôi"
        ]
        is_identity_gated_action = any(kw in msg_lower for kw in needs_identity_keywords)

        if not session.has_contact_info and is_identity_gated_action:
            logger.info("[LazyGate:Intercept] Khách vãng lai chạm vào tính năng cần định danh -> Yêu cầu để lại thông tin.")
            gate_reply = (
                "Dạ để Rentzy hỗ trợ nàng giữ mẫu đầm chuẩn size và kết nối chuyên viên tư vấn phục vụ chu đáo nhất, "
                "nàng vui lòng chia sẻ giúp Rentzy Tên và Số điện thoại liên hệ nhé ạ! 🌸"
            )
            # Ghi nhận hội thoại
            session_service.add_message(req.session_id, role="user", content=req.message)
            session_service.add_message(req.session_id, role="assistant", content=gate_reply, intent="require_contact")

            return ChatResponse(
                session_id=req.session_id,
                intent="require_contact",
                intent_title="Cần thông tin liên hệ",
                confidence=1.0,
                reply_message=gate_reply,
                require_contact_info=True,
                handled_by="lazy_gate",
            )

        # 3. Ghi tin nhắn user vào Session Store
        session_service.add_message(req.session_id, role="user", content=req.message)

        # 4. Bảo mật PII: Mask SĐT/Email ngẫu nhiên trong nội dung tin nhắn trước khi đưa vào LLM
        safe_message = mask_pii_in_text(req.message)

        # 5. Chạy LangGraph StateGraph Execution
        state_input = {
            "session_id": req.session_id,
            "message": safe_message
        }
        
        graph_output = dialogue_graph.invoke(state_input)

        intent_code = graph_output.get("intent", "out_of_scope")
        intent_info = INTENT_CATALOG.get(intent_code, {})
        intent_title = intent_info.get("title", "Khác")
        reply = graph_output.get("reply_message", "Rentzy xin chào Nàng! Nàng cần hỗ trợ gì ạ?")

        # 6. Ghi tin nhắn assistant vào Session Store và cập nhật current_intent
        session_service.add_message(req.session_id, role="assistant", content=reply, intent=intent_code)

        handled_by = graph_output.get("handled_by", "supervisor")
        logger.info(
            "[Supervisor:Outbound] Hoàn tất | Handled By: [%s] | Reply Length: %d chars\n"
            "============================================================",
            handled_by,
            len(reply),
        )

        return ChatResponse(
            session_id=req.session_id,
            intent=intent_code,
            intent_title=intent_title,
            confidence=round(float(graph_output.get("confidence", 1.0)), 2),
            reply_message=reply,
            need_clarification=bool(graph_output.get("need_clarification", False)),
            suggest_sales=bool(graph_output.get("suggest_sales", False)),
            suggested_options=graph_output.get("suggested_options"),
            sources=graph_output.get("sources"),
            products=graph_output.get("products"),
            handled_by=handled_by,
            require_contact_info=False,
        )


    except Exception as e:
        logger.error(f"Lỗi khi xử lý hội thoại chat: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi xử lý hệ thống AskMe: {str(e)}"
        )
