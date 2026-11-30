"""Small backend handlers shared by the unified tool registry."""

from __future__ import annotations

from pydantic import Field

from app.agents.product.prompts import VISUAL_SEARCH_UPLOAD_ACTION
from app.core.actions import ActionResult
from app.core.tools import EmptyToolInput, ToolExecutionContext, ToolInput, ToolResult
from app.services.session import session_service
from app.services.visual_contact_interest import visual_interest_product


class VisualContactOfferInput(ToolInput):
    message: str = Field(default="", max_length=500)
    intent_confirmed: bool = False


class VisualCatalogSearchInput(ToolInput):
    image_bytes: bytes = Field(repr=False, min_length=1)
    image_mime_type: str = Field(min_length=1, max_length=100)
    message: str = Field(default="", max_length=500)
    constraints: dict = Field(default_factory=dict)
    limit: int = Field(default=4, ge=1, le=4)


def handle_visual_catalog_search(
    context: ToolExecutionContext,
    tool_input: VisualCatalogSearchInput,
) -> ToolResult:
    from app.services.visual_catalog_pipeline import run_visual_catalog_pipeline

    if context.remaining_seconds() <= 0:
        raise TimeoutError("visual tool deadline expired")
    try:
        data = run_visual_catalog_pipeline(
            image_bytes=tool_input.image_bytes,
            message=tool_input.message,
            constraints=tool_input.constraints,
            limit=tool_input.limit,
        )
    except TimeoutError:
        raise
    except Exception:
        return ToolResult(
            status="service_unavailable",
            response_code="TOOL_PROVIDER_UNAVAILABLE",
            provider="catalog_visual_pipeline",
            data={
                "visual_result_type": "unavailable",
                "visual_search_issue": "processing_unavailable",
                "products": [],
                "recommendation_products": [],
            },
        )
    return ToolResult(
        status="success",
        response_code="VISUAL_CATALOG_SEARCH_COMPLETED",
        data=data,
        provider=str(data.get("provider") or "catalog_visual_pipeline"),
    )


def handle_visual_search_guidance(
    context: ToolExecutionContext,
    tool_input: EmptyToolInput,
) -> ActionResult:
    del context, tool_input
    return ActionResult(
        status="success",
        response_code="VISUAL_SEARCH_GUIDANCE_READY",
        reply_message="",
        actions=[dict(VISUAL_SEARCH_UPLOAD_ACTION)],
        action_name="show_visual_search_guidance",
    )


def handle_visual_contact_offer(
    context: ToolExecutionContext,
    tool_input: VisualContactOfferInput,
) -> ActionResult:
    session_id = context.session_id
    session = session_service.get_session(session_id)
    product = visual_interest_product(
        session,
        tool_input.message,
        intent_confirmed=tool_input.intent_confirmed,
    )
    if product is None:
        return ActionResult(
            status="failed",
            response_code="VISUAL_CONTACT_NOT_ELIGIBLE",
            reply_message="",
        )

    selected = {
        "product_id": str(product.get("product_id") or product.get("id")),
        "name": product.get("name"),
    }
    if session.has_contact_info and context.verified_identity.get("phone"):
        from app.services.consultation_export import enqueue_contact

        profile = context.verified_identity
        enqueue_contact(
            session_id,
            phone=profile["phone"],
            name=profile.get("name"),
            email=profile.get("email"),
            authorized=True,
        )
        session_service.mark_consultation_requested(session_id)
        return ActionResult(
            status="success",
            response_code="VISUAL_CONSULTATION_RECORDED",
            reply_message="",
            data={"offer_contact": False, "product": selected},
        )

    session_service.mark_contact_invited(session_id)
    return ActionResult(
        status="requires_information",
        response_code="VISUAL_CONTACT_INFO_REQUIRED",
        missing_fields=["phone"],
        reply_message="",
        data={"offer_contact": True, "product": selected},
    )
