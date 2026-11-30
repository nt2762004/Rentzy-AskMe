"""Hybrid action workflow: LLM/UI resolve intent, backend validates and executes."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Optional

from pydantic import ValidationError

from app.core.actions import (
    ActionRegistry,
    ActionRequest,
    ActionResult,
    PendingAction,
)
from app.core.tools import ToolDefinition, ToolExecutionContext
from app.core.observability import log_agent_event, record_tool_execution
from app.services.contact_capture import capture_contact
from app.services.session import session_service
from app.tools.registry import ACTION_REGISTRY, TOOL_REGISTRY


logger = logging.getLogger(__name__)


ACTION_INTENTS = {
    "show_visual_search_guidance": "product",
    "get_support_hotline": "support",
    "get_zalo_support": "support",
    "get_showroom_address": "overview",
    "request_consultation": "support",
    "offer_visual_contact": "product",
    "search_catalog": "product",
    "get_product_detail": "product",
    "visual_catalog_search": "product",
}


class ToolExecutor:
    def __init__(self, registry: ActionRegistry):
        self.registry = registry

    def intent_for(self, action_name: str) -> str:
        return ACTION_INTENTS.get(action_name, "overview")

    def display_text_for(self, action_name: str) -> str:
        definition = self.registry.require(action_name)
        return definition.display_text or action_name

    def execute(
        self,
        session_id: str,
        request: ActionRequest,
        *,
        user_confirmed: bool = False,
        grounded_product_ids: Optional[set[str]] = None,
    ) -> ActionResult:
        definition = self.registry.get(request.name)
        if definition is None:
            log_agent_event(
                logger, "tool", "tool_rejected", level=logging.WARNING,
                tool=request.name, source=request.source,
                result_status="rejected", reason="not_registered",
                response_code="TOOL_NOT_REGISTERED", call_id=request.call_id,
            )
            return ActionResult(
                status="rejected",
                response_code="TOOL_NOT_REGISTERED",
                reply_message="",
                action_name=request.name,
                call_id=request.call_id,
            )
        effective_source = request.source
        if (
            request.name == "offer_visual_contact"
            and request.source == "llm"
            and request.arguments.get("intent_confirmed") is True
        ):
            # Compatibility for persisted classifier output. This internal tool
            # remains absent from planner_catalog and revalidates session state.
            effective_source = "internal"
        if effective_source not in definition.allowed_sources:
            return self._rejected(
                request.name,
                "source_not_allowed",
                response_code="TOOL_SOURCE_NOT_ALLOWED",
                call_id=request.call_id,
                source=effective_source,
            )
        confirmed = user_confirmed or effective_source == "heuristic"

        untrusted_arguments = dict(request.arguments or {})
        if definition.requires_verified_identity:
            # Never validate or execute identity values proposed by the model.
            for protected_field in ("full_name", "phone", "email"):
                untrusted_arguments.pop(protected_field, None)
        try:
            validated_input = definition.input_model.model_validate(
                untrusted_arguments
            )
        except ValidationError:
            return self._rejected(
                request.name,
                "arguments_invalid",
                response_code="TOOL_ARGUMENTS_INVALID",
                call_id=request.call_id,
                source=effective_source,
            )

        log_agent_event(
            logger, "tool", "tool_selected",
            tool=request.name, source=effective_source, call_id=request.call_id,
        )
        session = session_service.get_session(session_id)
        profile = dict(session.user_profile or {})
        verified_identity = {
            "name": profile.get("name"),
            "phone": profile.get("phone"),
            "email": profile.get("email"),
        }
        pending_arguments = validated_input.model_dump(exclude_none=True)
        pending_arguments.update(
            {key: value for key, value in verified_identity.items() if value}
        )

        missing = [
            field for field in definition.required_fields
            if not pending_arguments.get(field)
        ]
        if definition.requires_verified_identity and not session.has_contact_info:
            for field in ("phone",):
                if field not in missing:
                    missing.append(field)

        if missing:
            pending = PendingAction(
                name=request.name,
                arguments=pending_arguments,
                missing_fields=missing,
                status="waiting_for_information",
                source=effective_source,
                user_confirmed=confirmed,
            )
            session_service.set_pending_action(session_id, pending)
            log_agent_event(
                logger, "tool_result", "tool_requires_information",
                tool=pending.name, result_status="requires_information",
                response_code="TOOL_IDENTITY_REQUIRED", call_id=request.call_id,
            )
            return ActionResult(
                status="requires_information",
                response_code="TOOL_IDENTITY_REQUIRED",
                missing_fields=missing,
                reply_message="",
                action_name=request.name,
                call_id=request.call_id,
            )

        if definition.requires_confirmation and not confirmed:
            return self._rejected(
                request.name,
                "confirmation_required",
                response_code="TOOL_CONFIRMATION_REQUIRED",
                call_id=request.call_id,
                source=effective_source,
            )

        context = ToolExecutionContext(
            session_id=session_id,
            call_id=request.call_id,
            source=effective_source,
            confidence=request.confidence,
            deadline=time.monotonic() + definition.timeout_seconds,
            user_confirmed=confirmed,
            verified_identity={
                key: value for key, value in verified_identity.items() if value
            },
            grounded_product_ids=frozenset(grounded_product_ids or ()),
        )
        return self._execute_handler(
            context,
            definition,
            validated_input,
            pending=None,
        )

    def execute_plan(
        self,
        session_id: str,
        requests: list[ActionRequest],
    ) -> list[ActionResult]:
        """Execute one bounded planner pass; never start an autonomous loop."""

        definitions = [self.registry.get(request.name) for request in requests]
        read_only_count = sum(
            1 for definition in definitions if definition and not definition.side_effect
        )
        side_effect_count = sum(
            1 for definition in definitions if definition and definition.side_effect
        )
        if read_only_count > 3 or side_effect_count > 1:
            return [ActionResult(
                status="rejected",
                response_code="TOOL_PLAN_LIMIT_EXCEEDED",
            )]
        return [self.execute(session_id, request) for request in requests]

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
            return self._rejected(
                pending.name,
                "definition_missing_on_resume",
                response_code="TOOL_NOT_REGISTERED",
            )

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
                reply_message="",
                action_name=pending.name,
            )

        if definition.requires_confirmation and not pending.user_confirmed:
            pending.status = "cancelled"
            session_service.set_pending_action(session_id, pending)
            return self._rejected(
                pending.name,
                "confirmation_required_on_resume",
                response_code="TOOL_CONFIRMATION_REQUIRED",
                call_id=pending.action_id,
                source="resume",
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
        tool_arguments = {
            key: value
            for key, value in arguments.items()
            if key not in {"full_name", "name", "phone", "email"}
        }
        try:
            validated_input = definition.input_model.model_validate(tool_arguments)
        except ValidationError:
            pending.status = "failed"
            session_service.set_pending_action(session_id, pending)
            return ActionResult(
                status="rejected",
                response_code="TOOL_ARGUMENTS_INVALID",
                tool_name=pending.name,
                call_id=pending.action_id,
            )
        context = ToolExecutionContext(
            session_id=session_id,
            call_id=pending.action_id,
            source="resume",
            deadline=time.monotonic() + definition.timeout_seconds,
            user_confirmed=True,
            verified_identity={key: value for key, value in profile.items() if value},
        )
        return self._execute_handler(context, definition, validated_input, pending=pending)

    def _execute_handler(
        self,
        context: ToolExecutionContext,
        definition: ToolDefinition,
        tool_input: Any,
        *,
        pending: Optional[PendingAction],
    ) -> ActionResult:
        session_id = context.session_id
        if pending:
            pending.status = "executing"
            session_service.set_pending_action(session_id, pending)
        started = time.perf_counter()
        try:
            if context.remaining_seconds() <= 0:
                raise TimeoutError("tool deadline expired before execution")
            log_agent_event(
                logger,
                "tool",
                "tool_started",
                tool=definition.name,
                source=context.source,
                call_id=context.call_id,
            )
            result = definition.handler(context, tool_input)
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            if context.remaining_seconds() <= 0:
                result = ActionResult(
                    status="service_unavailable",
                    response_code="TOOL_TIMEOUT",
                    tool_name=definition.name,
                    call_id=context.call_id,
                )
            result.response_mode = definition.response_mode
            result.action_name = definition.name
            result.call_id = context.call_id
            result.duration_ms = duration_ms
            if pending:
                pending.status = "completed" if result.status == "success" else "failed"
                session_service.set_pending_action(session_id, pending)
            log_agent_event(
                logger, "tool_result", "tool_completed",
                tool=definition.name, result_status=result.status,
                response_code=result.response_code,
                duration_ms=duration_ms, call_id=context.call_id,
                provider=result.provider,
            )
            record_tool_execution(
                definition.name,
                result.status,
                time.perf_counter() - started,
            )
            return result
        except TimeoutError:
            if pending:
                pending.status = "failed"
                session_service.set_pending_action(session_id, pending)
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            log_agent_event(
                logger, "tool_result", "tool_timeout", level=logging.WARNING,
                tool=definition.name, result_status="service_unavailable",
                response_code="TOOL_TIMEOUT", duration_ms=duration_ms,
                call_id=context.call_id,
            )
            record_tool_execution(definition.name, "service_unavailable", duration_ms / 1000)
            return ActionResult(
                status="service_unavailable",
                response_code="TOOL_TIMEOUT",
                tool_name=definition.name,
                call_id=context.call_id,
                duration_ms=duration_ms,
            )
        except Exception as exc:
            if pending:
                pending.status = "failed"
                session_service.set_pending_action(session_id, pending)
            log_agent_event(
                logger, "tool_result", "tool_failed", level=logging.ERROR,
                tool=definition.name, result_status="failed",
                reason=type(exc).__name__, response_code="TOOL_EXECUTION_FAILED",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                call_id=context.call_id,
            )
            record_tool_execution(
                definition.name,
                "failed",
                time.perf_counter() - started,
            )
            return ActionResult(
                status="failed",
                response_code="TOOL_EXECUTION_FAILED",
                reply_message="",
                action_name=definition.name,
                call_id=context.call_id,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                data={"error_type": type(exc).__name__},
            )

    @staticmethod
    def _rejected(
        action_name: str,
        reason: str,
        *,
        response_code: str = "TOOL_EXECUTION_FAILED",
        call_id: Optional[str] = None,
        source: Optional[str] = None,
    ) -> ActionResult:
        log_agent_event(
            logger, "tool", "tool_rejected", level=logging.WARNING,
            tool=action_name, source=source, result_status="rejected", reason=reason,
            response_code=response_code, call_id=call_id,
        )
        return ActionResult(
            status="rejected",
            response_code=response_code,
            reply_message="",
            action_name=action_name,
            call_id=call_id,
        )


tool_executor = ToolExecutor(TOOL_REGISTRY)

# Transitional public names. There is only one registry and one executor.
ActionWorkflowService = ToolExecutor
action_workflow_service = tool_executor
