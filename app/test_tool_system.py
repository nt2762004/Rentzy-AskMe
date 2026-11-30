from types import SimpleNamespace

from app.core.tools import ToolCall
from app.core.config import Settings
from app.graph.dialogue_graph import route_next_step
from app.services import action_workflow


def test_registry_exposes_public_tools_but_hides_internal_tools():
    catalog = action_workflow.TOOL_REGISTRY.planner_catalog("llm")
    names = {item["name"] for item in catalog}

    assert "search_catalog" in names
    assert "get_product_detail" in names
    assert "request_consultation" in names
    assert "offer_visual_contact" not in names
    assert all("input_schema" in item for item in catalog)


def test_executor_rejects_unknown_and_invalid_tool_calls():
    unknown = action_workflow.tool_executor.execute(
        "tool-contract",
        ToolCall(name="invented_tool", source="llm"),
    )
    invalid = action_workflow.tool_executor.execute(
        "tool-contract",
        ToolCall(
            name="search_catalog",
            source="llm",
            arguments={"query": "váy", "limit": 99},
        ),
    )

    assert (unknown.status, unknown.response_code) == (
        "rejected", "TOOL_NOT_REGISTERED"
    )
    assert (invalid.status, invalid.response_code) == (
        "rejected", "TOOL_ARGUMENTS_INVALID"
    )


def test_llm_contact_fields_cannot_bypass_backend_identity(monkeypatch):
    session = SimpleNamespace(user_profile={}, has_contact_info=False)
    monkeypatch.setattr(
        action_workflow.session_service,
        "get_session",
        lambda _: session,
    )
    monkeypatch.setattr(
        action_workflow.session_service,
        "set_pending_action",
        lambda *_: session,
    )

    result = action_workflow.tool_executor.execute(
        "tool-identity",
        ToolCall(
            name="request_consultation",
            source="llm",
            arguments={"phone": "0900000000", "full_name": "Model guessed"},
        ),
    )

    assert result.status == "requires_information"
    assert result.missing_fields == ["phone"]


def test_product_detail_requires_backend_grounded_id(monkeypatch):
    session = SimpleNamespace(
        product_contexts=[], visual_searches=[], user_profile={}, has_contact_info=False
    )
    monkeypatch.setattr(
        action_workflow.session_service,
        "get_session",
        lambda _: session,
    )

    result = action_workflow.tool_executor.execute(
        "tool-product",
        ToolCall(
            name="get_product_detail",
            source="llm",
            arguments={"product_id": "123"},
        ),
    )

    assert result.status == "rejected"
    assert result.response_code == "PRODUCT_ID_NOT_GROUNDED"


def test_executor_rejects_unbounded_plans():
    calls = [
        ToolCall(name="get_support_hotline", source="llm")
        for _ in range(4)
    ]

    results = action_workflow.tool_executor.execute_plan("tool-plan", calls)

    assert len(results) == 1
    assert results[0].response_code == "TOOL_PLAN_LIMIT_EXCEEDED"


def test_call_id_is_preserved_through_execution(monkeypatch):
    session = SimpleNamespace(user_profile={}, has_contact_info=False)
    monkeypatch.setattr(action_workflow.session_service, "get_session", lambda _: session)
    request = ToolCall(name="get_support_hotline", source="llm", call_id="call-123")

    result = action_workflow.tool_executor.execute("tool-call-id", request)

    assert result.status == "success"
    assert result.call_id == "call-123"
    assert result.duration_ms is not None


def test_side_effect_needs_backend_confirmation(monkeypatch):
    session = SimpleNamespace(
        user_profile={"phone": "0901234567"}, has_contact_info=True,
    )
    monkeypatch.setattr(action_workflow.session_service, "get_session", lambda _: session)

    result = action_workflow.tool_executor.execute(
        "tool-confirmation",
        ToolCall(name="request_consultation", source="llm"),
    )

    assert result.status == "rejected"
    assert result.response_code == "TOOL_CONFIRMATION_REQUIRED"


def test_catalog_tool_routes_to_product_graph():
    assert route_next_step({
        "action_name": "search_catalog",
        "intent": "product",
        "confidence": 1.0,
    }) == "product_agent"


def test_unified_flags_do_not_enable_production_implicitly():
    production = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        SESSION_AUTH_ENFORCED=True,
        ADMIN_PASSWORD="a-production-only-secret-123",
        CORS_ALLOWED_ORIGINS="https://example.com",
    )

    assert production.ENABLE_UNIFIED_PRODUCT_TOOL_GRAPH is False
    assert production.ENABLE_UNIFIED_VISUAL_TOOL is False
