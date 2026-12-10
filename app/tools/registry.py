"""Single registry of tool definitions; execution remains in the service layer."""

from app.agents.overview.actions import handle_get_showroom_address
from app.agents.product.tools import (
    CatalogSearchInput,
    ProductDetailInput,
    handle_get_product_detail,
    handle_search_catalog,
)
from app.agents.support.actions import (
    handle_get_support_hotline,
    handle_get_zalo_support,
    handle_request_consultation,
)
from app.core.tools import EmptyToolInput, ToolDefinition, ToolRegistry
from app.tools.handlers import (
    VisualContactOfferInput,
    VisualCatalogSearchInput,
    handle_visual_catalog_search,
    handle_visual_contact_offer,
    handle_visual_search_guidance,
)


TOOL_REGISTRY = ToolRegistry(
    (
        ToolDefinition(
            name="show_visual_search_guidance",
            description="Show image-upload guidance when the customer asks to search by photo.",
            input_model=EmptyToolInput,
            handler=handle_visual_search_guidance,
            allowed_sources=frozenset({"llm", "ui", "heuristic"}),
            category="guidance",
            display_text="Tôi muốn tìm sản phẩm bằng hình ảnh",
        ),
        ToolDefinition(
            name="get_support_hotline",
            description="Return the official customer-support hotline.",
            input_model=EmptyToolInput,
            handler=handle_get_support_hotline,
            allowed_sources=frozenset({"llm", "ui", "heuristic"}),
            category="support",
            display_text="Tôi muốn xem hotline CSKH Rentzy",
            response_mode="template",
        ),
        ToolDefinition(
            name="get_zalo_support",
            description="Return the official Zalo support channel.",
            input_model=EmptyToolInput,
            handler=handle_get_zalo_support,
            allowed_sources=frozenset({"llm", "heuristic"}),
            category="support",
            display_text="Tôi muốn liên hệ Rentzy qua Zalo",
            response_mode="template",
        ),
        ToolDefinition(
            name="get_showroom_address",
            description="Return the official Rentzy showroom address.",
            input_model=EmptyToolInput,
            handler=handle_get_showroom_address,
            allowed_sources=frozenset({"llm", "ui", "heuristic"}),
            category="support",
            display_text="Tôi muốn xem địa chỉ showroom Rentzy",
        ),
        ToolDefinition(
            name="request_consultation",
            description="Request human consultation after verified contact information is available.",
            input_model=EmptyToolInput,
            handler=handle_request_consultation,
            allowed_sources=frozenset({"llm", "heuristic", "resume"}),
            category="support",
            required_fields=("phone",),
            requires_verified_identity=True,
            requires_confirmation=True,
            side_effect=True,
            display_text="Tôi muốn liên hệ chuyên viên tư vấn",
        ),
        ToolDefinition(
            name="visual_catalog_search",
            description="Run the backend visual catalog retrieval pipeline.",
            input_model=VisualCatalogSearchInput,
            handler=handle_visual_catalog_search,
            allowed_sources=frozenset({"internal"}),
            category="internal",
            timeout_seconds=120.0,
        ),
        ToolDefinition(
            name="offer_visual_contact",
            description="Internal policy tool for offering contact after a grounded visual match.",
            input_model=VisualContactOfferInput,
            handler=handle_visual_contact_offer,
            allowed_sources=frozenset({"internal"}),
            category="internal",
        ),
        ToolDefinition(
            name="search_catalog",
            description="Search Rentzy's live catalog using concrete clothing criteria.",
            input_model=CatalogSearchInput,
            handler=handle_search_catalog,
            allowed_sources=frozenset({"llm", "internal"}),
            category="catalog",
        ),
        ToolDefinition(
            name="get_product_detail",
            description="Read authoritative details for a backend-grounded Rentzy product ID.",
            input_model=ProductDetailInput,
            handler=handle_get_product_detail,
            allowed_sources=frozenset({"llm", "internal"}),
            category="catalog",
        ),
    )
)

# One-release compatibility name.
ACTION_REGISTRY = TOOL_REGISTRY
