"""
Unit tests for the configured LLM model pool and failover.
"""

from unittest.mock import MagicMock, patch
import time
import pytest
from google.genai import errors

from app.services.llm import LLMServiceUnavailableError, llm_service
from app.core.config import settings


def test_model_pool_order():
    with patch.object(settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"), patch.object(
        settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash"]
    ):
        assert llm_service.get_model_pool() == [
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.6-flash",
        ]


def test_visual_pool_never_uses_general_fallbacks():
    with patch.object(settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"), patch.object(
        settings,
        "GENERAL_LLM_FALLBACK_MODELS",
        ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
    ):
        assert llm_service.get_model_pool(
            primary_model="gemini-3.5-flash",
            fallback_models=["gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
        ) == [
            "gemini-3.5-flash",
            "gemini-3.6-flash",
            "gemini-3.8-flash",
            "gemini-4-hydrogen",
            "gemini-3.5-flash-lite",
        ]
        assert llm_service.get_model_pool(
            primary_model="",
            fallback_models=["gemini-3.6-flash"],
        ) == ["gemini-3.6-flash"]


def test_visual_emergency_fallback_is_appended_to_legacy_pool():
    legacy_pool = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen"]
    assert llm_service.get_model_pool(
        primary_model="gemini-3.5-flash",
        fallback_models=[*legacy_pool, settings.VISUAL_LLM_EMERGENCY_FALLBACK_MODEL],
    ) == [
        "gemini-3.5-flash",
        *legacy_pool,
        "gemini-3.5-flash-lite",
    ]


def test_empty_model_pool_fails_explicitly():
    with patch.object(settings, "GENERAL_LLM_MODEL_NAME", ""), patch.object(
        settings, "GENERAL_LLM_FALLBACK_MODELS", []
    ):
        with pytest.raises(LLMServiceUnavailableError):
            llm_service.get_model_pool()


def test_llm_service_failover_on_503():
    """Kiểm tra khi model đầu tiên bị 503 UNAVAILABLE, hệ thống tự động chuyển sang model thứ 2."""
    mock_client = MagicMock()

    # The preferred model fails, then the next enabled model succeeds.
    mock_response = MagicMock()
    mock_response.text = "Phản hồi từ model dự phòng"

    def side_effect(model, contents, config=None):
        if model == "gemini-3.1-flash-lite":
            raise Exception("503 UNAVAILABLE. This model is currently experiencing high demand.")
        return mock_response

    mock_client.models.generate_content.side_effect = side_effect

    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"
    ), patch.object(settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash"]):
        res = llm_service.generate_content("Test câu hỏi")
        assert res.text == "Phản hồi từ model dự phòng"
        assert mock_client.models.generate_content.call_count == 2
        calls = mock_client.models.generate_content.call_args_list
        assert calls[0].kwargs["model"] == "gemini-3.1-flash-lite"
        assert calls[1].kwargs["model"] == "gemini-3.5-flash"


def test_llm_service_failover_on_gemini_server_error_500():
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        errors.ServerError(500, {"error": {"code": 500, "message": "internal error"}}),
        MagicMock(text="Phản hồi từ model dự phòng"),
    ]
    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"
    ), patch.object(settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash-lite"]):
        result = llm_service.generate_content("Test câu hỏi")

    assert result.text == "Phản hồi từ model dự phòng"
    assert [call.kwargs["model"] for call in mock_client.models.generate_content.call_args_list] == [
        "gemini-3.1-flash-lite", "gemini-3.5-flash-lite",
    ]


def test_provider_error_diagnostics_are_sanitized(caplog):
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        errors.ServerError(
            503,
            {
                "error": {
                    "code": 503,
                    "message": "This model is currently experiencing high demand. secret-prompt",
                }
            },
        ),
        MagicMock(text="fallback ok"),
    ]

    with patch.object(llm_service, "_client", mock_client), caplog.at_level("WARNING"):
        result = llm_service.generate_content(
            "private customer message",
            primary_model="gemini-3.5-flash",
            fallback_models=["gemini-3.5-flash-lite"],
        )

    assert result.text == "fallback ok"
    assert "status=503" in caplog.text
    assert "reason=high_demand" in caplog.text
    assert "secret-prompt" not in caplog.text
    assert "private customer message" not in caplog.text


def test_provider_deadline_is_distinct_from_client_timeout():
    provider_error = errors.ServerError(
        504,
        {"error": {"code": 504, "message": "DEADLINE_EXCEEDED"}},
    )
    assert llm_service._error_status_code(provider_error) == 504
    assert llm_service._error_reason(provider_error) == "provider_deadline"
    assert llm_service._error_reason(TimeoutError("local timeout")) == "client_timeout"


@pytest.mark.parametrize(("message", "reason"), [
    ("API key not valid", "api_key_invalid"),
    ("API_KEY_EXPIRED", "api_key_expired"),
    ("Your API key was reported as leaked", "api_key_leaked"),
    ("User location is not supported for the API use", "location_unsupported"),
    ("Free tier is not available for this project", "free_tier_restricted"),
    ("Enable billing", "billing_required"),
    ("API_KEY_IP_ADDRESS_BLOCKED", "api_key_restricted"),
    ("SERVICE_DISABLED", "api_disabled"),
    ('Unknown name "thinkingConfig"', "unsupported_request_field"),
    ("Feature not supported", "unsupported_request"),
    ("FAILED_PRECONDITION", "failed_precondition"),
    ("Request rejected", "invalid_request"),
])
def test_bad_request_has_actionable_reason_without_free_text(message, reason):
    error = errors.ClientError(400, {"error": {"code": 400, "message": message}})
    assert llm_service._error_reason(error) == reason


def test_nonrecoverable_error_logs_diagnostics_and_preserves_exception(caplog):
    error = errors.ClientError(400, {"error": {
        "code": 400, "status": "INVALID_ARGUMENT",
        "message": 'API key not valid. private customer message secret-key secret-token',
        "details": [{"reason": "API_KEY_INVALID", "metadata": {
            "key": "secret-key", "token": "secret-token",
        }}],
    }})
    client = MagicMock()
    client.models.generate_content.side_effect = error
    with patch.object(llm_service, "_client", client), caplog.at_level("WARNING"):
        with pytest.raises(errors.ClientError) as raised:
            llm_service.generate_content(
                "private customer message", primary_model="gemini-3.1-flash-lite",
                fallback_models=["gemini-3.5-flash"],
            )
    assert raised.value is error
    assert client.models.generate_content.call_count == 1
    for expected in ("[LLMService:ProviderError]", "operation=generate_content",
                     "model=gemini-3.1-flash-lite", "sdk=", "status=400",
                     "provider_status=INVALID_ARGUMENT", "reason=api_key_invalid",
                     "provider_reason=API_KEY_INVALID"):
        assert expected in caplog.text
    for secret in ("private customer message", "secret-key", "secret-token", "Traceback"):
        assert secret not in caplog.text


def test_diagnostics_never_echo_untrusted_provider_fields(caplog):
    error = errors.ClientError(400, {"error": {
        "code": 400, "status": "customer-secret-status",
        "message": 'Unknown name "thinkingConfig": customer-secret-prompt\nFORGED_LOG',
        "details": [
            {"reason": "customer-secret-reason", "metadata": {"token": "secret-token"}},
            {"fieldViolations": [{"field": "private.customer-data", "description": "secret-desc"}]},
        ],
    }})
    with caplog.at_level("WARNING"):
        llm_service._log_provider_error(error, "gemini-secret\nFORGED_MODEL", operation="generate_content")
    assert "model=redacted" in caplog.text
    assert "provider_status=unknown" in caplog.text
    assert "reason=unsupported_request_field" in caplog.text
    assert "provider_reason=none" in caplog.text
    assert "fields=thinkingConfig" in caplog.text
    for secret in ("customer-secret", "secret-token", "secret-desc", "private.customer-data", "FORGED"):
        assert secret not in caplog.text


@pytest.mark.parametrize("payload", [None, [], {"error": None}, {"error": []},
                                      {"error": {"status": [], "details": [None, {"reason": []}]}}])
def test_malformed_error_metadata_does_not_mask_original_failure(payload, caplog):
    error = RuntimeError("private failure text")
    error.details = payload
    with caplog.at_level("WARNING"):
        llm_service._log_provider_error(error, "gemini-3.1-flash-lite", operation="generate_content")
    assert "provider_status=unknown" in caplog.text
    assert "private failure text" not in caplog.text


def test_chat_error_is_logged_before_generate_fallback(caplog):
    error = errors.ClientError(400, {"error": {
        "code": 400, "status": "FAILED_PRECONDITION", "message": "Enable billing; secret-token",
    }})
    client = MagicMock()
    client.chats.create.side_effect = error
    client.models.generate_content.return_value = MagicMock(text="fallback ok")
    with patch.object(llm_service, "_client", client), caplog.at_level("WARNING"):
        assert llm_service.send_chat_message(
            "private prompt", primary_model="gemini-3.1-flash-lite", fallback_models=[],
        ) == "fallback ok"
    assert "operation=chat" in caplog.text
    assert "provider_status=FAILED_PRECONDITION" in caplog.text
    assert "reason=billing_required" in caplog.text
    assert "private prompt" not in caplog.text
    assert "secret-token" not in caplog.text


def test_visual_failover_does_not_downgrade_to_general_model():
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = RuntimeError("503 UNAVAILABLE")

    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"
    ):
        with pytest.raises(LLMServiceUnavailableError):
            llm_service.generate_content(
                "visual query",
                primary_model="gemini-3.5-flash",
                fallback_models=["gemini-3.6-flash"],
            )

    assert [call.kwargs["model"] for call in mock_client.models.generate_content.call_args_list] == [
        "gemini-3.5-flash",
        "gemini-3.6-flash",
    ]


def test_newer_model_config_omits_ignored_sampling_parameters():
    from google.genai import types

    original = types.GenerateContentConfig(
        system_instruction="Compare the images",
        temperature=0.1,
        top_p=0.8,
        top_k=20,
        response_mime_type="application/json",
    )
    for model_name in ("gemini-3.8-flash", "gemini-4-hydrogen"):
        adapted = llm_service._config_for_model(original, model_name)
        assert adapted.temperature is None
        assert adapted.top_p is None
        assert adapted.top_k is None
        assert adapted.system_instruction == original.system_instruction
        assert adapted.response_mime_type == "application/json"
    assert original.temperature == 0.1
    assert llm_service._config_for_model(original, "gemini-3.6-flash") is original


def test_visual_failover_reaches_hydrogen_with_compatible_config():
    from google.genai import types

    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        RuntimeError("503 UNAVAILABLE"),
        RuntimeError("503 UNAVAILABLE"),
        RuntimeError("503 UNAVAILABLE"),
        MagicMock(text="ok"),
    ]
    with patch.object(llm_service, "_client", mock_client):
        result = llm_service.generate_content(
            "visual query",
            config=types.GenerateContentConfig(temperature=0.1, response_mime_type="application/json"),
            primary_model="gemini-3.5-flash",
            fallback_models=["gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen"],
        )

    assert result.text == "ok"
    calls = mock_client.models.generate_content.call_args_list
    assert [call.kwargs["model"] for call in calls] == [
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
    ]
    assert calls[0].kwargs["config"].temperature == 0.1
    assert calls[2].kwargs["config"].temperature is None
    assert calls[3].kwargs["config"].response_mime_type == "application/json"


def test_chat_uses_compatible_config_when_new_model_is_selected():
    mock_client = MagicMock()
    mock_chat = MagicMock()
    mock_chat.send_message.return_value = MagicMock(text="Xin chào")
    mock_client.chats.create.return_value = mock_chat

    with patch.object(llm_service, "_client", mock_client):
        reply = llm_service.send_chat_message(
            "Xin chào", primary_model="gemini-4-hydrogen", fallback_models=[]
        )

    assert reply == "Xin chào"
    config = mock_client.chats.create.call_args.kwargs["config"]
    assert config.temperature is None


def test_llm_service_chat_failover_on_429():
    """Kiểm tra khi chat gặp 429 RATE_LIMIT, tự động chuyển sang model tiếp theo."""
    mock_client = MagicMock()

    mock_res_ok = MagicMock()
    mock_res_ok.text = "Chat thành công từ model dự phòng"

    mock_chat_ok = MagicMock()
    mock_chat_ok.send_message.return_value = mock_res_ok

    def chat_side_effect(model, config=None):
        if model == "gemini-3.1-flash-lite":
            raise Exception("429 RESOURCE_EXHAUSTED. Rate limit exceeded.")
        return mock_chat_ok

    mock_client.chats.create.side_effect = chat_side_effect

    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"
    ), patch.object(settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash"]):
        reply = llm_service.send_chat_message("Test chat")
        assert reply == "Chat thành công từ model dự phòng"
        assert mock_client.chats.create.call_count == 2


def test_each_generate_fallback_has_its_own_30_second_timeout():
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        RuntimeError("503 UNAVAILABLE"),
        MagicMock(text="fallback ok"),
    ]
    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "LLM_FALLBACK_TIMEOUT_SECONDS", 30.0
    ):
        assert llm_service.generate_content(
            "hello", primary_model="primary", fallback_models=["fallback"]
        ).text == "fallback ok"

    primary, fallback = mock_client.models.generate_content.call_args_list
    assert primary.kwargs["config"].http_options.timeout == 25_000
    assert fallback.kwargs["config"].http_options.timeout == 30_000
    assert fallback.kwargs["config"].http_options.retry_options.attempts == 1


def test_slow_generate_fallback_moves_to_next_model_without_waiting_for_worker():
    mock_client = MagicMock()

    def generate(*, model, contents, config):
        if model == "primary":
            raise RuntimeError("503 UNAVAILABLE")
        if model == "slow":
            time.sleep(0.2)
            return MagicMock(text="late")
        return MagicMock(text="next model")

    mock_client.models.generate_content.side_effect = generate
    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "LLM_FALLBACK_TIMEOUT_SECONDS", 0.03
    ):
        started = time.monotonic()
        response = llm_service.generate_content(
            "hello", primary_model="primary", fallback_models=["slow", "next"]
        )
        elapsed = time.monotonic() - started

    assert response.text == "next model"
    assert elapsed < 0.18


def test_chat_fallback_uses_30_second_http_timeout():
    mock_client = MagicMock()
    mock_chat = MagicMock()
    mock_chat.send_message.return_value = MagicMock(text="chat ok")

    def create(*, model, config):
        if model == "primary":
            raise RuntimeError("503 UNAVAILABLE")
        return mock_chat

    mock_client.chats.create.side_effect = create
    with patch.object(llm_service, "_client", mock_client), patch.object(
        settings, "LLM_FALLBACK_TIMEOUT_SECONDS", 30.0
    ):
        assert llm_service.send_chat_message(
            "hello", primary_model="primary", fallback_models=["fallback"]
        ) == "chat ok"

    primary, fallback = mock_client.chats.create.call_args_list
    assert primary.kwargs["config"].http_options is None
    assert fallback.kwargs["config"].http_options.timeout == 30_000
    assert fallback.kwargs["config"].http_options.retry_options.attempts == 1
