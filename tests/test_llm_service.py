"""
Unit tests for the configured LLM model pool and failover.
"""

from unittest.mock import MagicMock, patch
import pytest

from app.services.llm import LLMServiceUnavailableError, llm_service
from app.core.config import settings


def test_model_pool_order():
    with patch.object(settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"), patch.object(
        settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash", "gemini-3.6-flash"]
    ):
        assert llm_service.get_model_pool() == [
            "gemini-3.1-flash-lite",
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
            fallback_models=["gemini-3.6-flash"],
        ) == [
            "gemini-3.5-flash",
            "gemini-3.6-flash",
        ]
        assert llm_service.get_model_pool(
            primary_model="",
            fallback_models=["gemini-3.6-flash"],
        ) == ["gemini-3.6-flash"]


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
