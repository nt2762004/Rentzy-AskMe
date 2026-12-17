"""
Unified LLM service with configurable model failover.

Tự động chuyển đổi mượt mà khi gặp lỗi 503 UNAVAILABLE, high demand, 429 RATE_LIMIT hoặc quá tải.
"""

import logging
import re
from threading import Lock
import time
from importlib.metadata import PackageNotFoundError, version
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from typing import Any, List, Optional
from google import genai
from google.genai import types
from app.core.config import settings

logger = logging.getLogger(__name__)

try:
    _GENAI_SDK_VERSION = version("google-genai")
except PackageNotFoundError:
    _GENAI_SDK_VERSION = "unknown"

_PROVIDER_STATUSES = frozenset({
    "INVALID_ARGUMENT", "FAILED_PRECONDITION", "UNAUTHENTICATED",
    "PERMISSION_DENIED", "NOT_FOUND", "RESOURCE_EXHAUSTED", "INTERNAL",
    "UNAVAILABLE", "DEADLINE_EXCEEDED", "CANCELLED", "UNKNOWN",
})
_PROVIDER_REASONS = frozenset({
    "API_KEY_INVALID", "API_KEY_EXPIRED", "API_KEY_SERVICE_BLOCKED",
    "API_KEY_HTTP_REFERRER_BLOCKED", "API_KEY_IP_ADDRESS_BLOCKED",
    "API_KEY_ANDROID_APP_BLOCKED", "API_KEY_IOS_APP_BLOCKED",
    "API_KEY_NOT_FOUND", "API_KEY_LEAKED", "BILLING_DISABLED",
    "BILLING_NOT_ACTIVE", "SERVICE_DISABLED", "CONSUMER_INVALID",
    "ACCESS_TOKEN_EXPIRED", "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
    "FREE_TIER_UNAVAILABLE", "FREE_TIER_VERIFICATION_REQUIRED",
})
_REQUEST_FIELDS = (
    "temperature", "top_p", "topP", "top_k", "topK",
    "response_mime_type", "responseMimeType", "response_schema", "responseSchema",
    "system_instruction", "systemInstruction", "thinking_config", "thinkingConfig",
    "max_output_tokens", "maxOutputTokens", "candidate_count", "candidateCount",
    "tools", "tool_config", "toolConfig", "generation_config", "generationConfig",
)


class LLMServiceUnavailableError(RuntimeError):
    """All configured LLM providers/models are temporarily unavailable."""

    def __init__(self, message: str, *, cause: Optional[Exception] = None):
        super().__init__(message)
        self.cause = cause


class LLMService:
    """Service điều phối tập trung các mô hình Gemini với cơ chế Failover tự động."""

    def __init__(self):
        self._client: Optional[genai.Client] = None
        self._cooldown_lock = Lock()
        self._model_cooldown_until: dict[str, float] = {}
        self.cooldown_skip_count: int = 0
        self.rate_limit_wait_count: int = 0
        self.rate_limit_wait_seconds: float = 0.0

    def clear_model_cooldowns(self) -> None:
        """Reset rate-limit cooldown state (primarily for tests or manual resets)."""
        with self._cooldown_lock:
            self._model_cooldown_until.clear()
            self.cooldown_skip_count = 0
            self.rate_limit_wait_count = 0
            self.rate_limit_wait_seconds = 0.0

    @staticmethod
    def _extract_retry_after_seconds(exc: Exception) -> Optional[float]:
        """Parse provider retry delay hints when present without trusting free text."""
        retry_after = getattr(exc, "retry_after", None)
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            return float(retry_after)
        match = re.search(r"retry\s*(?:in|after)?\s*(\d+(?:\.\d+)?)\s*s", str(exc).lower())
        if match:
            try:
                value = float(match.group(1))
                if value > 0:
                    return min(value, 120.0)
            except ValueError:
                return None
        return None

    def _mark_model_rate_limited(self, model_name: str, exc: Exception) -> None:
        """Put a rate-limited model on temporary cooldown so consecutive turns skip it."""
        if self._error_reason(exc) != "rate_limited":
            return
        configured = max(0.0, float(settings.LLM_RATE_LIMIT_COOLDOWN_SECONDS))
        hinted = self._extract_retry_after_seconds(exc) or 0.0
        duration = max(configured, hinted)
        if duration <= 0:
            return
        until = time.monotonic() + duration
        with self._cooldown_lock:
            prev = self._model_cooldown_until.get(model_name, 0.0)
            if until > prev:
                self._model_cooldown_until[model_name] = until

    def _prioritize_and_wait_pool(self, models: List[str]) -> List[str]:
        """Return ready models first; wait briefly if all are cooled and waiting is enabled."""
        if not models:
            return models
        now = time.monotonic()
        with self._cooldown_lock:
            ready = [m for m in models if self._model_cooldown_until.get(m, 0.0) <= now]
            cooled = [
                (self._model_cooldown_until.get(m, 0.0), m)
                for m in models
                if self._model_cooldown_until.get(m, 0.0) > now
            ]
        if ready:
            if cooled:
                with self._cooldown_lock:
                    self.cooldown_skip_count += len(cooled)
                return ready + [m for _, m in sorted(cooled, key=lambda item: item[0])]
            return ready

        cooled.sort(key=lambda item: item[0])
        soonest_remaining = max(0.0, cooled[0][0] - now)
        max_wait = max(0.0, float(settings.LLM_RATE_LIMIT_WAIT_SECONDS))
        if max_wait > 0.0 and soonest_remaining > 0.0:
            sleep_for = min(soonest_remaining, max_wait)
            logger.warning(
                "  [LLMService:RateLimitWait] all_models_cooled=true wait_s=%.2f soonest_model=%s",
                sleep_for,
                cooled[0][1],
            )
            time.sleep(sleep_for)
            with self._cooldown_lock:
                self.rate_limit_wait_count += 1
                self.rate_limit_wait_seconds += sleep_for
            now_after = time.monotonic()
            with self._cooldown_lock:
                ready_after = [m for _, m in cooled if self._model_cooldown_until.get(m, 0.0) <= now_after]
                still_cooled = [m for _, m in cooled if self._model_cooldown_until.get(m, 0.0) > now_after]
            return ready_after + still_cooled
        return [m for _, m in cooled]

    @property
    def client(self) -> genai.Client:
        if self._client is None and settings.GEMINI_API_KEY:
            self._client = genai.Client(api_key=settings.GEMINI_API_KEY)
        return self._client

    def get_model_pool(
        self,
        primary_model: Optional[str] = None,
        fallback_models: Optional[List[str]] = None,
    ) -> List[str]:
        """Return a task's model pool without mixing it with another task's fallbacks."""
        primary = settings.GENERAL_LLM_MODEL_NAME if primary_model is None else primary_model
        fallbacks = settings.GENERAL_LLM_FALLBACK_MODELS if fallback_models is None else fallback_models
        pool: List[str] = []
        seen: set[str] = set()
        for model in [primary, *fallbacks]:
            model = model.strip()
            key = model.lower()
            if model and key not in seen:
                pool.append(model)
                seen.add(key)
        if not pool:
            raise LLMServiceUnavailableError("Không có model LLM khả dụng trong cấu hình.")
        return pool

    @staticmethod
    def _is_recoverable_error(exc: Exception) -> bool:
        """Kiểm tra xem lỗi có phải do quá tải/tạm thời để tự động chuyển sang model khác."""
        status_code = getattr(exc, "code", None)
        if not isinstance(status_code, int):
            status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int) and (status_code in {408, 429} or 500 <= status_code < 600):
            return True
        err_str = str(exc).lower()
        return (
            "500" in err_str
            or "502" in err_str
            or "503" in err_str
            or "504" in err_str
            or "429" in err_str
            or "unavailable" in err_str
            or "resource_exhausted" in err_str
            or "high demand" in err_str
            or "overloaded" in err_str
            or "temporarily unavailable" in err_str
            or "quota" in err_str
            or "not found" in err_str
            or "404" in err_str
            or "timeout" in err_str
            or "timeout" in type(exc).__name__.lower()
        )

    @staticmethod
    def _error_status_code(exc: Exception) -> Optional[int]:
        """Extract an HTTP status without logging provider response contents."""
        for attribute in ("code", "status_code"):
            value = getattr(exc, attribute, None)
            if isinstance(value, int):
                return value
        return None

    @classmethod
    def _error_reason(cls, exc: Exception) -> str:
        """Map provider errors to stable, non-sensitive diagnostic codes."""
        status_code = cls._error_status_code(exc)
        message = str(exc).lower()
        if status_code in {400, 401, 403}:
            if "api_key_invalid" in message or "api key not valid" in message:
                return "api_key_invalid"
            if "api_key_expired" in message or "api key expired" in message:
                return "api_key_expired"
            if "leaked" in message and "key" in message:
                return "api_key_leaked"
            if "user location is not supported" in message or "not available in your country" in message:
                return "location_unsupported"
            if "free tier" in message or "free_tier" in message:
                return "free_tier_restricted"
            if "billing" in message:
                return "billing_required"
            if "api_key_" in message and "blocked" in message:
                return "api_key_restricted"
            if "service_disabled" in message or "api has not been used" in message:
                return "api_disabled"
            if "unknown name" in message or "unknown field" in message:
                return "unsupported_request_field"
            if "not supported" in message or "unsupported" in message:
                return "unsupported_request"
            if "failed_precondition" in message:
                return "failed_precondition"
            if status_code == 401:
                return "authentication_failed"
            if status_code == 403:
                return "permission_denied"
            return "invalid_request"
        if status_code == 429 or "resource_exhausted" in message or "quota" in message:
            return "rate_limited"
        if status_code == 503:
            return "high_demand" if "high demand" in message else "provider_unavailable"
        if status_code == 504 or "deadline_exceeded" in message:
            return "provider_deadline"
        if status_code == 502:
            return "provider_bad_gateway"
        if status_code == 500:
            return "provider_internal"
        if status_code == 404 or "not found" in message:
            return "model_not_found"
        if status_code == 408:
            return "provider_timeout"
        if "timeout" in message or "timeout" in type(exc).__name__.lower():
            return "client_timeout"
        return "provider_error"

    @classmethod
    def _log_provider_error(cls, exc: Exception, model_name: str, *, operation: str) -> None:
        """Log only allowlisted diagnostics; provider messages may echo prompts/secrets."""
        provider_status = "unknown"
        provider_reasons: set[str] = set()
        payload = getattr(exc, "details", None)
        if payload is None:
            payload = getattr(exc, "response_json", None)
        if isinstance(payload, list) and len(payload) == 1:
            payload = payload[0]
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        if isinstance(error, dict):
            status = error.get("status")
            if isinstance(status, str) and status in _PROVIDER_STATUSES:
                provider_status = status
            details = error.get("details", [])
            if isinstance(details, list):
                for detail in details:
                    reason = detail.get("reason") if isinstance(detail, dict) else None
                    if isinstance(reason, str) and reason in _PROVIDER_REASONS:
                        provider_reasons.add(reason)
        # Match fixed tokens only. Never print response JSON, free text, metadata,
        # field paths, request contents, URLs, headers, or exception tracebacks.
        message = str(exc)
        fields = [field for field in _REQUEST_FIELDS if re.search(
            r"(?<![\w])" + re.escape(field) + r"(?![\w])", message
        )]
        safe_model = model_name if re.fullmatch(
            r"(?:models/)?gemini-[a-zA-Z0-9.-]{1,80}", model_name
        ) and "AIza" not in model_name else "redacted"
        logger.warning(
            "[LLMService:ProviderError] operation=%s model=%s sdk=%s "
            "status=%s provider_status=%s reason=%s provider_reason=%s fields=%s",
            operation, safe_model, _GENAI_SDK_VERSION,
            cls._error_status_code(exc) or "none", provider_status,
            cls._error_reason(exc), ",".join(sorted(provider_reasons)) or "none",
            ",".join(fields) or "none",
        )

    @staticmethod
    def _config_with_timeout(
        config: Optional[types.GenerateContentConfig], seconds: float, *, fallback: bool
    ) -> types.GenerateContentConfig:
        """Set an SDK HTTP timeout so timed-out worker threads also stop promptly."""
        options = config.http_options if config is not None else None
        updates: dict[str, Any] = {"timeout": max(1, int(seconds * 1000))}
        if fallback:
            updates["retry_options"] = types.HttpRetryOptions(attempts=1)
        options = options.model_copy(update=updates) if options else types.HttpOptions(**updates)
        return (config or types.GenerateContentConfig()).model_copy(
            update={"http_options": options}
        )

    @staticmethod
    def _run_bounded(call, seconds: float):
        """Do not wait for a timed-out SDK call when moving to the next model."""
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            return executor.submit(call).result(timeout=seconds)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _config_for_model(
        config: Optional[types.GenerateContentConfig], model_name: str
    ) -> Optional[types.GenerateContentConfig]:
        """Adapt generation settings for Gemini versions that ignore sampling controls."""
        if config is None:
            return None
        match = re.match(r"^gemini-(\d+)(?:\.(\d+))?(?:-|$)", model_name.lower())
        if not match:
            return config
        major, minor = int(match.group(1)), int(match.group(2) or 0)
        if major < 4 and (major != 3 or minor < 8):
            return config
        values = config.model_dump(exclude_none=True)
        for field in ("temperature", "top_p", "top_k"):
            values.pop(field, None)
        return types.GenerateContentConfig(**values)

    def generate_content(
        self,
        contents: Any,
        config: Optional[types.GenerateContentConfig] = None,
        primary_model: Optional[str] = None,
        timeout: float = 25.0,
        fallback_models: Optional[List[str]] = None,
    ) -> Any:
        """
        Gọi generate_content với timeout riêng cho model chính và từng model dự phòng.
        """
        models = self._prioritize_and_wait_pool(
            self.get_model_pool(primary_model, fallback_models)
        )
        last_error = None

        for idx, model_name in enumerate(models):
            attempt_timeout = timeout if idx == 0 else settings.LLM_FALLBACK_TIMEOUT_SECONDS
            try:
                if idx > 0:
                    logger.warning(
                        "  [LLMService:Failover] Model trước quá tải/chậm. Tự động chuyển sang model dự phòng: [%s]",
                        model_name,
                    )

                model_config = self._config_with_timeout(
                    self._config_for_model(config, model_name),
                    attempt_timeout,
                    fallback=idx > 0,
                )
                response = self._run_bounded(
                    lambda: self.client.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=model_config,
                    ),
                    attempt_timeout,
                )

                if idx > 0:
                    logger.info("  [LLMService:Failover] Model dự phòng [%s] phản hồi THÀNH CÔNG!", model_name)

                return response

            except FutureTimeoutError:
                last_error = TimeoutError(f"Model [{model_name}] vượt quá giới hạn timeout {attempt_timeout}s.")
                logger.warning(
                    "  [LLMService:Timeout] model=%s status=none reason=client_timeout limit=%.1fs",
                    model_name,
                    attempt_timeout,
                )
                continue
            except Exception as exc:
                last_error = exc
                self._mark_model_rate_limited(model_name, exc)
                self._log_provider_error(exc, model_name, operation="generate_content")
                if self._is_recoverable_error(exc):
                    if idx < len(models) - 1:
                        logger.warning(
                            "  [LLMService:Failover] model=%s type=%s status=%s reason=%s next=true",
                            model_name,
                            type(exc).__name__,
                            self._error_status_code(exc) or "none",
                            self._error_reason(exc),
                        )
                        continue
                    raise LLMServiceUnavailableError(
                        "Tất cả model LLM tạm thời không khả dụng.",
                        cause=exc,
                    ) from exc
                raise exc

        if last_error:
            if self._is_recoverable_error(last_error):
                raise LLMServiceUnavailableError(
                    "Tất cả model LLM tạm thời không khả dụng.",
                    cause=last_error,
                ) from last_error
            raise last_error

    def send_chat_message(
        self,
        prompt: str,
        tools: Optional[List[Any]] = None,
        temperature: float = 0.2,
        primary_model: Optional[str] = None,
        fallback_models: Optional[List[str]] = None,
        system_instruction: Optional[str] = None,
    ) -> Optional[str]:
        """
        Gửi tin nhắn chat kèm Agentic Tool Calling (AFC) với pool model theo tác vụ.
        """
        models = self._prioritize_and_wait_pool(
            self.get_model_pool(primary_model, fallback_models)
        )
        last_error = None

        for idx, model_name in enumerate(models):
            started = time.monotonic()
            fallback_timeout = settings.LLM_FALLBACK_TIMEOUT_SECONDS if idx > 0 else None
            try:
                if idx > 0:
                    logger.warning(
                        "  [LLMService:ChatFailover] Model trước quá tải. Tự động chuyển sang model: [%s] (tools=%s)",
                        model_name,
                        bool(tools),
                    )

                chat_config = types.GenerateContentConfig(
                    tools=tools or None,
                    temperature=temperature,
                    system_instruction=system_instruction,
                )

                chat_config = self._config_for_model(chat_config, model_name)
                if fallback_timeout is not None:
                    chat_config = self._config_with_timeout(
                        chat_config, fallback_timeout, fallback=True
                    )
                chat = self.client.chats.create(
                    model=model_name,
                    config=chat_config,
                )
                remaining = (
                    max(0.001, fallback_timeout - (time.monotonic() - started))
                    if fallback_timeout is not None else None
                )
                res = (
                    self._run_bounded(lambda: chat.send_message(prompt), remaining)
                    if remaining is not None else chat.send_message(prompt)
                )
                if res and res.text:
                    if idx > 0:
                        logger.info("  [LLMService:ChatFailover] Model [%s] phản hồi THÀNH CÔNG!", model_name)
                    return res.text.strip()

            except Exception as exc:
                last_error = exc
                self._mark_model_rate_limited(model_name, exc)
                self._log_provider_error(exc, model_name, operation="chat")
                if fallback_timeout is not None and time.monotonic() - started >= fallback_timeout:
                    logger.warning(
                        "  [LLMService:ChatTimeout] model=%s status=none reason=client_timeout limit=%.1fs",
                        model_name,
                        fallback_timeout,
                    )
                    if idx < len(models) - 1:
                        continue
                    raise LLMServiceUnavailableError(
                        "Tất cả model LLM tạm thời không khả dụng.", cause=exc
                    ) from exc
                if self._is_recoverable_error(exc) and idx < len(models) - 1:
                    logger.warning(
                        "  [LLMService:ChatFailover] model=%s type=%s status=%s reason=%s next=true",
                        model_name,
                        type(exc).__name__,
                        self._error_status_code(exc) or "none",
                        self._error_reason(exc),
                    )
                    continue

                # Nếu là model cuối cùng hoặc lỗi khác, thử cứu vãn bằng generate_content thuần
                logger.warning("  [LLMService:ChatFailover] Chat thất bại với [%s], fallback sang generate_content...", model_name)
                try:
                    remaining = (
                        max(0.0, fallback_timeout - (time.monotonic() - started))
                        if fallback_timeout is not None else 25.0
                    )
                    if remaining <= 0:
                        raise TimeoutError("Model fallback đã hết thời gian xử lý")
                    res = self.generate_content(
                        contents=prompt,
                        config=types.GenerateContentConfig(system_instruction=system_instruction),
                        primary_model=model_name,
                        fallback_models=[],
                        timeout=remaining,
                    )
                    if res and res.text:
                        return res.text.strip()
                except Exception:
                    pass
                if self._is_recoverable_error(exc):
                    raise LLMServiceUnavailableError(
                        "Tất cả model LLM tạm thời không khả dụng.",
                        cause=exc,
                    ) from exc
                raise exc

        if last_error:
            if self._is_recoverable_error(last_error):
                raise LLMServiceUnavailableError(
                    "Tất cả model LLM tạm thời không khả dụng.",
                    cause=last_error,
                ) from last_error
            raise last_error
        return None


llm_service = LLMService()
