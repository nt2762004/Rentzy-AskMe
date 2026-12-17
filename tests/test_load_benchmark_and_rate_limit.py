"""Tests for LLM rate-limit cooldown/wait and GA4-modeled capacity benchmark runner."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.core.config import settings
from app.services.llm import LLMService, LLMServiceUnavailableError, llm_service
from app.services.load_benchmark import (
    RateLimitPacer,
    detect_rate_limit,
    format_markdown_report,
    run_benchmark_stage,
)
from app.tasks import run_capacity_benchmark


def test_llm_service_puts_429_model_on_cooldown_and_skips_it():
    service = LLMService()
    mock_client = MagicMock()
    calls = []

    def side_effect(model, contents, config=None):
        calls.append(model)
        if model == "gemini-3.1-flash-lite":
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")
        return MagicMock(text=f"ok:{model}")

    mock_client.models.generate_content.side_effect = side_effect

    with patch.object(service, "_client", mock_client), patch.object(
        settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"
    ), patch.object(
        settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash"]
    ), patch.object(
        settings, "LLM_RATE_LIMIT_COOLDOWN_SECONDS", 30.0
    ):
        res1 = service.generate_content("first turn")
        res2 = service.generate_content("second turn")

    assert res1.text == "ok:gemini-3.5-flash"
    assert res2.text == "ok:gemini-3.5-flash"
    # Second turn skips cooled primary model immediately.
    assert calls == ["gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.5-flash"]
    assert service.cooldown_skip_count == 1


def test_llm_service_waits_when_all_models_cooled_and_wait_enabled(monkeypatch):
    service = LLMService()
    mock_client = MagicMock()
    fake_clock = [100.0]
    sleeps = []

    def fake_monotonic():
        return fake_clock[0]

    def fake_sleep(seconds):
        sleeps.append(seconds)
        fake_clock[0] += seconds

    monkeypatch.setattr("app.services.llm.time.monotonic", fake_monotonic)
    monkeypatch.setattr("app.services.llm.time.sleep", fake_sleep)

    attempts = [0]

    def side_effect(model, contents, config=None):
        attempts[0] += 1
        if attempts[0] <= 2:
            raise RuntimeError("429 RESOURCE_EXHAUSTED retry in 12s")
        return MagicMock(text="recovered after wait")

    mock_client.models.generate_content.side_effect = side_effect

    with patch.object(service, "_client", mock_client), patch.object(
        settings, "GENERAL_LLM_MODEL_NAME", "gemini-3.1-flash-lite"
    ), patch.object(
        settings, "GENERAL_LLM_FALLBACK_MODELS", ["gemini-3.5-flash"]
    ), patch.object(
        settings, "LLM_RATE_LIMIT_COOLDOWN_SECONDS", 12.0
    ), patch.object(
        settings, "LLM_RATE_LIMIT_WAIT_SECONDS", 20.0
    ):
        with pytest.raises(LLMServiceUnavailableError):
            service.generate_content("hit rate limit on all models")

        # Next call sees all models cooled -> sleeps 12s -> succeeds.
        res = service.generate_content("retry after window")

    assert res.text == "recovered after wait"
    assert len(sleeps) == 1 and sleeps[0] == pytest.approx(12.0, abs=0.1)
    assert service.rate_limit_wait_count == 1


def test_detect_rate_limit_and_pacer_cooldown_recovery():
    assert detect_rate_limit(429, {}, {"retry-after": "61"}) == (True, 61.0)
    assert detect_rate_limit(
        200,
        {"reply_error": "reply_generation_failed", "reply_message": "Xin lỗi, mình chưa thể tạo câu trả lời lúc này."},
        {},
    ) == (True, None)
    assert detect_rate_limit(200, {"visual_result_type": "no_confident_match"}, {}) == (False, None)

    sleeps = []

    class _FakeTarget:
        def __init__(self):
            self.calls = 0

        def create_session(self):
            return "s-bench", "t-bench"

        def post_chat(self, session_id, session_token, payload):
            self.calls += 1
            if self.calls == 1:
                return 429, {"detail": "rate limit"}, {"retry-after": "65"}
            if self.calls == 2:
                return 200, {
                    "reply_error": "reply_generation_failed",
                    "reply_message": "Xin lỗi, mình chưa thể tạo câu trả lời lúc này.",
                }, {}
            return 200, {"reply_message": "OK", "reply_segments": ["OK"]}, {}

        def post_visual_search(self, session_id, session_token, image_bytes, message):
            return 200, {"reply_message": "OK", "visual_result_type": "similar_match"}, {}

        def close(self):
            return None

    fake_now = [0.0]

    def fake_sleep(dt):
        sleeps.append(dt)
        fake_now[0] += dt

    with patch("app.services.load_benchmark.time.monotonic", side_effect=lambda: fake_now[0]):
        report = run_benchmark_stage(
            _FakeTarget(),
            stage_name="unit-paced",
            ccu=1,
            total_requests=3,
            target_rpm=0.0,
            cooldown_seconds=65.0,
            max_retries=3,
            include_visual=False,
            sleep_fn=fake_sleep,
        )

    assert report.rate_limit_hits == 1
    assert report.recovered_after_retry == 1
    assert report.cooldown_wait_events == 2
    assert report.retry_recovery_rate_pct == 100.0
    assert report.success_rate_pct == 100.0
    assert len(sleeps) == 2
    assert sleeps[0] == pytest.approx(65.0, abs=0.1)
    assert report.duration_wall_s == pytest.approx(135.0, abs=0.5)
    md = format_markdown_report([report], mode="live", environment_label="unit-test")
    assert "unit-paced" in md and "PASS" in md


def test_run_capacity_benchmark_offline_cli_smoke(tmp_path):
    llm_service.clear_model_cooldowns()
    out_json = tmp_path / "bench.json"
    out_md = tmp_path / "bench.md"
    code = run_capacity_benchmark.main([
        "--mode", "offline",
        "--ccu", "3",
        "--requests-per-stage", "10",
        "--mock-llm-delay-ms", "0",
        "--output-json", str(out_json),
        "--output-md", str(out_md),
    ])
    assert code == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(payload) == 1
    stage = payload[0]
    assert stage["ccu"] == 3
    assert stage["total_requests"] == 10
    assert stage["success_rate_pct"] >= 90.0
    assert stage["estimated_monthly_turns"] > 0
    assert out_md.read_text(encoding="utf-8").startswith("# Capacity Benchmark Report")
