"""Hybrid action workflow: LLM/UI resolve intent, backend validates and executes."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

from app.agents.product.prompts import (
    VISUAL_SEARCH_GUIDANCE_REPLY,
    VISUAL_SEARCH_UPLOAD_ACTION,
)
from app.agents.overview.actions import handle_get_showroom_address
from app.agents.support.actions import (
    handle_get_support_hotline,
    handle_get_zalo_support,
    handle_request_consultation,
)
from app.core.actions import (
    ActionDefinition,
    ActionRegistry,
    ActionRequest,
    ActionResult,
    PendingAction,
)
from app.services.contact_capture import build_contact_prompt, capture_contact
from app.services.session import session_service
from app.services.visual_contact_interest import visual_interest_product


logger = logging.getLogger(__name__)


def _handle_visual_search_guidance(
    session_id: str,
    arguments: Dict[str, Any],
) -> ActionResult:
    del session_id, arguments
    return ActionResult(
        status="success",
        response_code="VISUAL_SEARCH_GUIDANCE_READY",
        reply_message=VISUAL_SEARCH_GUIDANCE_REPLY,
        actions=[dict(VISUAL_SEARCH_UPLOAD_ACTION)],
        action_name="show_visual_search_guidance",
    )


def _handle_visual_contact_offer(session_id: str, arguments: Dict[str, Any]) -> ActionResult:
    message = str(arguments.get("message") or "")
    session = session_service.get_session(session_id)
    product = visual_interest_product(
        session, message,
        intent_confirmed=arguments.get("intent_confirmed") is True,
    )
    if product is None:
        return ActionResult(
            status="failed",
            response_code="VISUAL_CONTACT_NOT_ELIGIBLE",
            reply_message="Nàng muốn hỏi thêm điều gì về mẫu trang phục đó ạ?",
        )
    selected = {
        "product_id": str(product.get("product_id") or product.get("id")),
        "name": product.get("name"),
    }
    if session.has_contact_info and (session.user_profile or {}).get("phone"):
        from app.services.consultation_export import enqueue_contact
        profile = session.user_profile or {}
        enqueue_contact(
            session_id, phone=profile["phone"], name=profile.get("name"),
            email=profile.get("email"), authorized=True,
        )
        session_service.mark_consultation_requested(session_id)
        return ActionResult(
            status="success",
            response_code="VISUAL_CONSULTATION_RECORDED",
            reply_message=(
                "Mình đã ghi nhận Nàng muốn được tư vấn về mẫu này. "
                "Rentzy đã có thông tin liên hệ của Nàng; bộ phận chăm sóc khách hàng "
                "sẽ xem nội dung trao đổi và liên hệ hỗ trợ Nàng ạ."
            ),
            data={"offer_contact": False, "product": selected},
        )
    session_service.mark_contact_invited(session_id)
    return ActionResult(
        status="success",
        response_code="VISUAL_CONTACT_OFFERED",
        reply_message="Mình đã ghi nhận Nàng quan tâm mẫu này. Nếu muốn Rentzy tư vấn tiếp, Nàng có thể để lại số điện thoại bên dưới; mình sẽ chuyển nội dung trao đổi cho nhân viên ạ.",
        data={"offer_contact": True, "product": selected},
    )


ACTION_REGISTRY = ActionRegistry(
    (
        ActionDefinition(
            name="show_visual_search_guidance",
            handler=_handle_visual_search_guidance,
            allow_heuristic=True,
            allow_ui=True,
            display_text="Tôi muốn tìm sản phẩm bằng hình ảnh",
        ),
        ActionDefinition(
            name="get_support_hotline",
            handler=handle_get_support_hotline,
            allow_heuristic=True,
            allow_ui=True,
            display_text="Tôi muốn xem hotline CSKH Rentzy",
        ),
        ActionDefinition(
            name="get_zalo_support",
            handler=handle_get_zalo_support,
            allow_heuristic=True,
            display_text="Tôi muốn liên hệ Rentzy qua Zalo",
        ),
        ActionDefinition(
            name="get_showroom_address",
            handler=handle_get_showroom_address,
            allow_heuristic=True,
            allow_ui=True,
            display_text="Tôi muốn xem địa chỉ showroom Rentzy",
        ),
        ActionDefinition(
            name="request_consultation",
            handler=handle_request_consultation,
            required_fields=("phone",),
            requires_verified_identity=True,
            allow_heuristic=True,
            display_text="Tôi muốn liên hệ chuyên viên tư vấn",
        ),
        ActionDefinition(
            name="offer_visual_contact",
            handler=_handle_visual_contact_offer,
        ),
    )
)


ACTION_INTENTS = {
    "show_visual_search_guidance": "product",
    "get_support_hotline": "support",
    "get_zalo_support": "support",
    "get_showroom_address": "overview",
    "request_consultation": "support",
    "offer_visual_contact": "product",
}


class ActionWorkflowService:
    def __init__(self, registry: ActionRegistry):
        self.registry = registry

    def intent_for(self, action_name: str) -> str:
        return ACTION_INTENTS.get(action_name, "overview")

    def display_text_for(self, action_name: str) -> str:
        definition = self.registry.require(action_name)
        return definition.display_text or action_name

    def execute(self, session_id: str, request: ActionRequest) -> ActionResult:
        definition = self.registry.get(request.name)
        if definition is None:
            logger.warning(
                "[ActionWorkflow:Rejected] Action=%s Reason=not_registered",
                request.name,
            )
            return ActionResult(
                status="failed",
                response_code="ACTION_NOT_REGISTERED",
                reply_message="Rentzy chưa hỗ trợ thao tác này ạ.",
                action_name=request.name,
            )
        if request.source == "ui" and not definition.allow_ui:
            return self._rejected(request.name, "ui_not_allowed")
        if request.source == "heuristic" and not definition.allow_heuristic:
            return self._rejected(request.name, "heuristic_not_allowed")

        logger.info(
            "[ActionWorkflow:Resolved] Source=%s Action=%s",
            request.source,
            request.name,
        )
        session = session_service.get_session(session_id)
        arguments = dict(request.arguments or {})
        if definition.requires_verified_identity:
            # Identity fields are authoritative only when read from the backend
            # session or validated by resume_with_message. Never trust values
            # proposed by an LLM action call.
            for protected_field in ("full_name", "phone", "email"):
                arguments.pop(protected_field, None)
        profile = dict(session.user_profile or {})
        if profile.get("name"):
            arguments.setdefault("full_name", profile["name"])
        if profile.get("phone"):
            arguments.setdefault("phone", profile["phone"])
        if profile.get("email"):
            arguments.setdefault("email", profile["email"])

        missing = [field for field in definition.required_fields if not arguments.get(field)]
        if definition.requires_verified_identity and not session.has_contact_info:
            for field in ("phone",):
                if field not in missing:
                    missing.append(field)

        if missing:
            pending = PendingAction(
                name=request.name,
                arguments=arguments,
                missing_fields=missing,
                status="waiting_for_information",
                source=request.source,
            )
            session_service.set_pending_action(session_id, pending)
            contact_result = capture_contact(
                "",
                existing_profile={
                    "name": arguments.get("full_name"),
                    "phone": arguments.get("phone"),
                    "email": arguments.get("email"),
                },
                capture_pending=True,
            )
            logger.info(
                "[ActionWorkflow:Pending] ActionId=%s Action=%s Missing=%s",
                pending.action_id,
                pending.name,
                ",".join(missing),
            )
            return ActionResult(
                status="requires_information",
                response_code="CUSTOMER_IDENTITY_REQUIRED",
                missing_fields=missing,
                reply_message=build_contact_prompt(contact_result),
                action_name=request.name,
            )

        return self._execute_handler(
            session_id,
            definition,
            arguments,
            pending=None,
        )

    def resume_with_message(
        self,
        session_id: str,
        message: str,
        *,
        before_contact_confirmed: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Optional[ActionResult]:
        session = session_service.get_session(session_id)
        pending = session.pending_action
        if not pending or pending.status != "waiting_for_information":
            return None

        existing_profile = dict(session.user_profile or {})
        if pending.arguments.get("full_name"):
            existing_profile["name"] = pending.arguments["full_name"]
        for field in ("phone", "email"):
            if pending.arguments.get(field):
                existing_profile[field] = pending.arguments[field]

        captured = capture_contact(
            message,
            existing_profile=existing_profile,
            capture_pending=True,
        )
        arguments = dict(pending.arguments)
        if captured.profile.get("name"):
            arguments["full_name"] = captured.profile["name"]
        if captured.profile.get("phone"):
            arguments["phone"] = captured.profile["phone"]
        if captured.profile.get("email"):
            arguments["email"] = captured.profile["email"]

        definition = self.registry.get(pending.name)
        if definition is None:
            pending.status = "failed"
            session_service.set_pending_action(session_id, pending)
            return self._rejected(pending.name, "definition_missing_on_resume")

        missing = [field for field in definition.required_fields if not arguments.get(field)]
        if missing:
            pending.arguments = arguments
            pending.missing_fields = missing
            session_service.set_pending_action(session_id, pending)
            logger.info(
                "[ActionWorkflow:Pending] ActionId=%s Action=%s Missing=%s",
                pending.action_id,
                pending.name,
                ",".join(missing),
            )
            return ActionResult(
                status="requires_information",
                response_code=(
                    "CUSTOMER_PHONE_INVALID"
                    if captured.invalid_phone else "CUSTOMER_IDENTITY_REQUIRED"
                ),
                missing_fields=missing,
                reply_message=build_contact_prompt(captured),
                action_name=pending.name,
            )

        profile = {
            "name": str(arguments.get("full_name") or "").strip() or None,
            "phone": str(arguments["phone"]).strip(),
            "email": arguments.get("email"),
        }
        if before_contact_confirmed and not session.has_contact_info:
            before_contact_confirmed(profile)
        session_service.set_user_profile(session_id, profile=profile, is_guest=False)
        pending.arguments = arguments
        pending.missing_fields = []
        pending.status = "ready"
        session_service.set_pending_action(session_id, pending)
        logger.info(
            "[ActionWorkflow:Resumed] ActionId=%s Action=%s",
            pending.action_id,
            pending.name,
        )
        return self._execute_handler(
            session_id,
            definition,
            arguments,
            pending=pending,
        )

    def _execute_handler(
        self,
        session_id: str,
        definition: ActionDefinition,
        arguments: Dict[str, Any],
        *,
        pending: Optional[PendingAction],
    ) -> ActionResult:
        if pending:
            pending.status = "executing"
            session_service.set_pending_action(session_id, pending)
        try:
            result = definition.handler(session_id, arguments)
            result.response_mode = definition.response_mode
            result.action_name = definition.name
            if pending:
                pending.status = "completed" if result.status == "success" else "failed"
                session_service.set_pending_action(session_id, pending)
            logger.info(
                "[ActionWorkflow:Executed] ActionId=%s Action=%s Status=%s",
                pending.action_id if pending else "direct",
                definition.name,
                result.status,
            )
            return result
        except Exception as exc:
            if pending:
                pending.status = "failed"
                session_service.set_pending_action(session_id, pending)
            logger.error(
                "[ActionWorkflow:Rejected] Action=%s Reason=handler_error Type=%s",
                definition.name, type(exc).__name__,
            )
            return ActionResult(
                status="failed",
                response_code="ACTION_EXECUTION_FAILED",
                reply_message="Rentzy chưa thể hoàn tất thao tác này. Nàng vui lòng thử lại sau nhé ạ.",
                action_name=definition.name,
                data={"error_type": type(exc).__name__},
            )

    @staticmethod
    def _rejected(action_name: str, reason: str) -> ActionResult:
        logger.warning(
            "[ActionWorkflow:Rejected] Action=%s Reason=%s",
            action_name,
            reason,
        )
        return ActionResult(
            status="failed",
            response_code="ACTION_REJECTED",
            reply_message="Rentzy chưa thể thực hiện thao tác này ạ.",
            action_name=action_name,
        )


action_workflow_service = ActionWorkflowService(ACTION_REGISTRY)
