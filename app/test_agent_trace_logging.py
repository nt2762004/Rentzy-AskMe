import io
import json
import logging

from app.core.observability import (
    JsonLogFormatter,
    PrettyLogFormatter,
    _is_noisy_success,
    log_agent_event,
    set_trace_session,
)


def _record(**extra):
    record = logging.LogRecord(
        "app.test", logging.INFO, __file__, 1, "agent_selected", (), None
    )
    for name, value in extra.items():
        setattr(record, name, value)
    return record


def test_pretty_formatter_renders_compact_agent_step():
    rendered = PrettyLogFormatter().format(_record(
        request_id="request-123",
        stage="route",
        step=3,
        event="agent_selected",
        from_agent="supervisor",
        to_agent="product_agent",
        reason="intent_domain_map",
    ))

    assert "[request- #03] [ROUTE] agent_selected" in rendered
    assert "from_agent=supervisor" in rendered
    assert "to_agent=product_agent" in rendered
    assert "reason=intent_domain_map" in rendered


def test_pretty_formatter_renders_visual_trace_as_flat_ordered_step():
    rendered = PrettyLogFormatter().format(_record(
        request_id="visual-123",
        stage="tool_result",
        step=5,
        event="catalog_fingerprint_matched",
        tool="catalog_fingerprint",
        result_status="success",
    ))

    assert "[visual-1 #05] [TOOL_RESULT] catalog_fingerprint_matched" in rendered
    assert "├──" not in rendered
    assert "└──" not in rendered


def test_pretty_formatter_separates_each_new_chat_turn():
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(PrettyLogFormatter())
    logger = logging.getLogger("app.test.pretty_turn_separator")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)

    log_agent_event(
        logger, "inbound", "chat_request_received",
        source="message", message_chars=8,
    )

    rendered = output.getvalue()
    assert "\n===========================================\n\n" in rendered
    assert "[TURN " not in rendered
    assert "[INBOUND] chat_request_received" in rendered


def test_json_formatter_emits_valid_separator_record_before_new_turn():
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonLogFormatter())
    logger = logging.getLogger("app.test.json_turn_separator")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)

    log_agent_event(
        logger, "inbound", "chat_request_received",
        source="message", message_chars=8,
    )

    records = [json.loads(line) for line in output.getvalue().splitlines() if line]
    assert len(records) == 2
    assert records[0]["message"] == "==========================================="
    assert records[0]["event"] == "turn_separator"
    assert records[1]["stage"] == "inbound"
    assert records[1]["event"] == "chat_request_received"


def test_json_formatter_keeps_structured_trace_fields():
    payload = json.loads(JsonLogFormatter().format(_record(
        request_id="request-safe",
        stage="tool_result",
        step=5,
        event="tool_completed",
        tool="catalog_search",
        result_status="success",
        duration_ms=12.5,
    )))

    assert payload["request_id"] == "request-safe"
    assert payload["stage"] == "tool_result"
    assert payload["step"] == 5
    assert payload["tool"] == "catalog_search"
    assert payload["duration_ms"] == 12.5


def test_json_formatter_keeps_visual_result_without_tree_metadata():
    payload = json.loads(JsonLogFormatter().format(_record(
        request_id="visual-json",
        stage="decision",
        step=6,
        event="visual_match_selected",
        match_type="exact_match",
    )))

    assert "trace_depth" not in payload
    assert "branch" not in payload
    assert payload["match_type"] == "exact_match"


def test_route_templates_are_not_redacted():
    rendered = PrettyLogFormatter().format(_record(
        request_id="route-123",
        method="GET",
        route="/chat/history/{session_id}",
        status=200,
    ))

    assert "route=/chat/history/{session_id}" in rendered
    assert "route=redacted" not in rendered


def test_agent_event_redacts_arbitrary_text_and_hashes_session_reference():
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonLogFormatter())
    logger = logging.getLogger("app.test.trace_privacy")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)

    set_trace_session("chat_customer_session_123")
    log_agent_event(
        logger,
        "decision",
        "backend_policy_applied",
        reason="phone 0901234567",
        intent="product",
        unexpected_user_text="must never be logged",
    )

    rendered = output.getvalue()
    payload = json.loads(rendered)
    assert payload["reason"] == "redacted"
    assert payload["session_ref"].startswith("s:")
    assert "chat_customer_session_123" not in rendered
    assert "0901234567" not in rendered
    assert "must never be logged" not in rendered


def test_successful_probe_logs_are_suppressed_but_errors_are_kept():
    assert _is_noisy_success("/ready", 200) is True
    assert _is_noisy_success("/health", 204) is True
    assert _is_noisy_success("/metrics", 200) is True
    assert _is_noisy_success("/static/app.js", 304) is True
    assert _is_noisy_success("/ready", 503) is False
    assert _is_noisy_success("/chat", 200) is False
