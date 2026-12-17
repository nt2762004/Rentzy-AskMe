"""Capacity benchmark engine with Gemini Free-Tier rate-limit pacing and Docker telemetry."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from io import BytesIO
import json
import math
import os
import random
import re
import subprocess
from threading import Condition, Lock
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

import httpx
from PIL import Image

from app.core.runtime_memory import process_rss_mb


DEFAULT_MONTHLY_WEB_SESSIONS = 44_000
DEFAULT_CHAT_CONVERSION_LOW = 0.05
DEFAULT_CHAT_CONVERSION_HIGH = 0.12
DEFAULT_TURNS_PER_CHAT = 3.0


def _percentile(values: Sequence[float], pct: float) -> float:
    """Compute linear-interpolated percentile without mutating the input sequence."""
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * pct
    lower = math.floor(pos)
    upper = math.ceil(pos)
    if lower == upper:
        return float(ordered[lower])
    return float(ordered[lower] * (upper - pos) + ordered[upper] * (pos - lower))


def _benchmark_png_bytes() -> bytes:
    """Create a small valid PNG payload for visual-search workload requests."""
    buf = BytesIO()
    img = Image.new("RGB", (96, 128), color=(196, 62, 74))
    img.save(buf, format="PNG")
    return buf.getvalue()


@dataclass(frozen=True)
class WorkloadScenario:
    kind: str
    weight: float
    description: str


WORKLOAD_SCENARIOS: Tuple[WorkloadScenario, ...] = (
    WorkloadScenario("faq_greeting", 0.35, "Chào hỏi / địa chỉ showroom / hotline"),
    WorkloadScenario("rag_policy", 0.25, "Hỏi gói Membership & câu nối tiếp chính sách"),
    WorkloadScenario("burst_multi_turn", 0.20, "Gửi gộp 2 tin nhắn liên tiếp trong 1 lượt"),
    WorkloadScenario("visual_search", 0.15, "Tìm sản phẩm bằng ảnh PNG"),
    WorkloadScenario("contact_capture", 0.05, "Yêu cầu biểu mẫu liên hệ tư vấn"),
)


def build_weighted_scenario_plan(total_requests: int, *, seed: int = 42, include_visual: bool = True) -> List[str]:
    """Build a reproducible shuffled sequence matching Rentzy's GA4-derived workload mix."""
    if total_requests <= 0:
        return []
    scenarios = [s for s in WORKLOAD_SCENARIOS if include_visual or s.kind != "visual_search"]
    total_weight = sum(s.weight for s in scenarios)
    plan: List[str] = []
    for scenario in scenarios:
        count = int(round((scenario.weight / total_weight) * total_requests))
        plan.extend([scenario.kind] * count)
    while len(plan) < total_requests:
        plan.append(scenarios[len(plan) % len(scenarios)].kind)
    plan = plan[:total_requests]
    rng = random.Random(seed)
    rng.shuffle(plan)
    return plan


class RateLimitPacer:
    """Coordinate request pacing and shared 429 cooldown waits across benchmark workers."""

    def __init__(
        self,
        *,
        target_rpm: float = 0.0,
        cooldown_seconds: float = 65.0,
        clock_fn: Optional[Callable[[], float]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.target_rpm = max(0.0, float(target_rpm))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock = clock_fn or (lambda: time.monotonic())
        self._sleep = sleep_fn or (lambda dt: time.sleep(dt))
        self._cond = Condition(Lock())
        self._min_interval = (60.0 / self.target_rpm) if self.target_rpm > 0 else 0.0
        self._next_slot_at = 0.0
        self._cooldown_until = 0.0
        self.total_pace_wait_s = 0.0
        self.total_cooldown_wait_s = 0.0
        self.cooldown_wait_events = 0

    def acquire(self) -> float:
        """Wait until both the global RPM slot and any active 429 cooldown have elapsed."""
        waited = 0.0
        while True:
            with self._cond:
                now = self._clock()
                gate = max(self._next_slot_at, self._cooldown_until)
                if now >= gate:
                    self._next_slot_at = now + self._min_interval
                    return waited
                delay = gate - now
            self._sleep(delay)
            waited += delay
            with self._cond:
                if self._cooldown_until > self._clock() - delay:
                    self.total_cooldown_wait_s += delay
                else:
                    self.total_pace_wait_s += delay

    def trigger_cooldown(self, *, retry_after_s: Optional[float] = None, attempt: int = 1) -> float:
        """Pause all workers for the configured Free-Tier cooldown window and return sleep duration."""
        base = retry_after_s if (retry_after_s and retry_after_s > 0) else self.cooldown_seconds
        # Cap progressive backoff near 75s so a 60s Free-Tier window cleanly resets.
        wait_s = min(75.0, max(0.05, float(base) + (0.0 if retry_after_s else max(0, attempt - 1) * 5.0)))
        with self._cond:
            now = self._clock()
            target = now + wait_s
            if target > self._cooldown_until:
                self._cooldown_until = target
                self._next_slot_at = max(self._next_slot_at, target)
            self.cooldown_wait_events += 1
            remaining = max(0.0, self._cooldown_until - now)
        if remaining > 0:
            self._sleep(remaining)
            with self._cond:
                self.total_cooldown_wait_s += remaining
        return remaining


class BenchmarkTarget(Protocol):
    def create_session(self) -> Tuple[str, str]:
        ...

    def post_chat(
        self,
        session_id: str,
        session_token: str,
        payload: Mapping[str, Any],
    ) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        ...

    def post_visual_search(
        self,
        session_id: str,
        session_token: str,
        image_bytes: bytes,
        message: str,
    ) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        ...

    def close(self) -> None:
        ...


class HttpBenchmarkTarget:
    """Thread-safe HTTP target backed by httpx for live or Docker container runs."""

    def __init__(self, base_url: str, *, timeout_s: float = 125.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            limits=httpx.Limits(max_connections=128, max_keepalive_connections=32),
        )

    def create_session(self) -> Tuple[str, str]:
        resp = self._client.post("/api/v1/chat/session")
        resp.raise_for_status()
        data = resp.json()
        return str(data["session_id"]), str(data["session_token"])

    def post_chat(
        self,
        session_id: str,
        session_token: str,
        payload: Mapping[str, Any],
    ) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        body = {"session_id": session_id, **dict(payload)}
        resp = self._client.post(
            "/api/v1/chat",
            json=body,
            headers={"X-Rentzy-Session-Token": session_token},
        )
        headers = {k.lower(): v for k, v in resp.headers.items()}
        try:
            data = resp.json()
        except Exception:
            data = {"raw_text": resp.text[:300]}
        return resp.status_code, data if isinstance(data, dict) else {}, headers

    def post_visual_search(
        self,
        session_id: str,
        session_token: str,
        image_bytes: bytes,
        message: str,
    ) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        resp = self._client.post(
            "/api/v1/products/visual-search",
            data={"session_id": session_id, "message": message},
            files={"image": ("bench.png", image_bytes, "image/png")},
            headers={"X-Rentzy-Session-Token": session_token},
        )
        headers = {k.lower(): v for k, v in resp.headers.items()}
        try:
            data = resp.json()
        except Exception:
            data = {"raw_text": resp.text[:300]}
        return resp.status_code, data if isinstance(data, dict) else {}, headers

    def close(self) -> None:
        self._client.close()


@dataclass
class RequestSample:
    scenario: str
    endpoint: str
    status_code: int
    pure_latency_ms: float
    e2e_wall_ms: float
    cooldown_wait_s: float
    retries_used: int
    succeeded: bool
    is_fallback: bool
    is_rate_limited: bool
    error_reason: Optional[str] = None


@dataclass
class StageReport:
    stage_name: str
    ccu: int
    total_requests: int
    duration_wall_s: float
    pure_rps: float
    effective_rpm: float
    success_count: int
    fallback_count: int
    error_count: int
    rate_limit_hits: int
    recovered_after_retry: int
    cooldown_wait_events: int
    total_cooldown_wait_s: float
    success_rate_pct: float
    fallback_rate_pct: float
    retry_recovery_rate_pct: float
    p50_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float
    chat_p50_ms: float
    chat_p95_ms: float
    visual_p50_ms: float
    visual_p95_ms: float
    e2e_p95_ms: float
    db_pool_errors: int
    redis_lock_errors: int
    idle_rss_mb: Optional[float]
    peak_rss_mb: Optional[float]
    cpu_peak_pct: Optional[float]
    estimated_monthly_turns: int
    estimated_monthly_chat_sessions: int
    verdict: str
    verdict_notes: List[str] = field(default_factory=list)


def _parse_docker_mem_mib(mem_usage_text: str) -> Optional[float]:
    first = str(mem_usage_text or "").split("/", 1)[0].strip()
    match = re.match(r"^([\d.]+)\s*(KiB|MiB|GiB|kB|MB|GB|B)$", first, re.I)
    if not match:
        return None
    val = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "gib":
        return val * 1024.0
    if unit == "gb":
        return (val * 1000.0 * 1000.0 * 1000.0) / (1024.0 * 1024.0)
    if unit == "mib":
        return val
    if unit == "mb":
        return (val * 1000.0 * 1000.0) / (1024.0 * 1024.0)
    if unit == "kib":
        return val / 1024.0
    if unit == "kb":
        return (val * 1000.0) / (1024.0 * 1024.0)
    return val / (1024.0 * 1024.0)


def sample_docker_container_stats(container_name: str) -> Tuple[Optional[float], Optional[float]]:
    """Query `docker stats --no-stream` once and return (rss_mib, cpu_pct)."""
    if not container_name:
        return None, None
    try:
        proc = subprocess.run(
            ["docker", "stats", container_name, "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None, None
        mem_raw, cpu_raw = proc.stdout.strip().splitlines()[0].split("|", 1)
        mem_mib = _parse_docker_mem_mib(mem_raw)
        cpu_pct = float(cpu_raw.strip().rstrip("%")) if cpu_raw.strip().endswith("%") else None
        return mem_mib, cpu_pct
    except Exception:
        return None, None


def detect_rate_limit(
    status_code: int,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
) -> Tuple[bool, Optional[float]]:
    """Detect provider or API rate-limit exhaustion signals cleanly."""
    retry_after = None
    raw_retry = headers.get("retry-after")
    if raw_retry:
        try:
            retry_after = float(raw_retry)
        except ValueError:
            retry_after = None

    reply_error = str(body.get("reply_error") or "")
    visual_issue = str(body.get("visual_search_issue") or "")
    detail = str(body.get("detail") or "").lower()
    code = str(body.get("code") or "").lower()
    reply_msg = str(body.get("reply_message") or "").lower()

    if status_code == 429:
        return True, retry_after
    if status_code == 503 and code != "session_store_unavailable" and (
        "rate" in detail or "quota" in detail or "resource_exhausted" in detail or "429" in detail
    ):
        return True, retry_after
    if reply_error in {"model_unavailable", "reply_generation_failed"} and (
        "chưa thể tạo câu trả lời" in reply_msg or "quá tải" in reply_msg
    ):
        return True, retry_after
    if visual_issue == "processing_unavailable":
        return True, retry_after
    return False, None


def _is_fallback_reply(status_code: int, body: Mapping[str, Any]) -> bool:
    if status_code != 200:
        return False
    if body.get("reply_error"):
        return True
    msg = str(body.get("reply_message") or "").lower()
    return "chưa thể tạo câu trả lời lúc này" in msg


def _execute_scenario_once(
    target: BenchmarkTarget,
    session_id: str,
    session_token: str,
    scenario: str,
    png_bytes: bytes,
) -> Tuple[str, int, Dict[str, Any], Dict[str, str]]:
    if scenario == "faq_greeting":
        status, data, headers = target.post_chat(
            session_id, session_token, {"client_action": "get_showroom_address"},
        )
        return "/api/v1/chat", status, data, headers
    if scenario == "rag_policy":
        status, data, headers = target.post_chat(
            session_id, session_token, {"message": "Các gói Membership thành viên tại Rentzy gồm những gì?"},
        )
        return "/api/v1/chat", status, data, headers
    if scenario == "burst_multi_turn":
        status, data, headers = target.post_chat(
            session_id,
            session_token,
            {
                "message": "Phí ship đi tỉnh tính thế nào?\nNếu trả hàng qua nhà xe cần lưu ý gì?",
                "burst_messages": [
                    "Phí ship đi tỉnh tính thế nào?",
                    "Nếu trả hàng qua nhà xe cần lưu ý gì?",
                ],
            },
        )
        return "/api/v1/chat", status, data, headers
    if scenario == "visual_search":
        status, data, headers = target.post_visual_search(
            session_id, session_token, png_bytes, "Mẫu này giá sao và còn hàng không?",
        )
        return "/api/v1/products/visual-search", status, data, headers
    status, data, headers = target.post_chat(
        session_id, session_token, {"message": "Cho mình xin biểu mẫu liên hệ tư vấn"},
    )
    return "/api/v1/chat", status, data, headers


def run_benchmark_stage(
    target: BenchmarkTarget,
    *,
    stage_name: str,
    ccu: int,
    total_requests: int,
    target_rpm: float = 0.0,
    cooldown_seconds: float = 65.0,
    max_retries: int = 3,
    include_visual: bool = True,
    docker_container: Optional[str] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> StageReport:
    """Execute one bounded benchmark stage and return complete latency/capacity telemetry."""
    scenarios = build_weighted_scenario_plan(total_requests, include_visual=include_visual)
    pacer = RateLimitPacer(target_rpm=target_rpm, cooldown_seconds=cooldown_seconds, sleep_fn=sleep_fn)
    png_bytes = _benchmark_png_bytes()

    idle_rss, idle_cpu = sample_docker_container_stats(docker_container or "")
    if idle_rss is None:
        idle_rss = process_rss_mb()
    peak_rss = idle_rss or 0.0
    cpu_peak = idle_cpu or 0.0
    stats_lock = Lock()

    def _capture_resource_snapshot() -> None:
        nonlocal peak_rss, cpu_peak
        mem_mib, cpu_pct = sample_docker_container_stats(docker_container or "")
        if mem_mib is None:
            mem_mib = process_rss_mb()
        with stats_lock:
            if mem_mib is not None and mem_mib > peak_rss:
                peak_rss = mem_mib
            if cpu_pct is not None and cpu_pct > cpu_peak:
                cpu_peak = cpu_pct

    # Pre-create virtual user sessions (one per CCU worker) outside request pacing
    # or reuse cleanly across each worker's assigned requests.
    worker_sessions: List[Tuple[str, str]] = [target.create_session() for _ in range(max(1, ccu))]
    work_buckets: List[List[str]] = [[] for _ in range(max(1, ccu))]
    for idx, kind in enumerate(scenarios):
        work_buckets[idx % len(work_buckets)].append(kind)

    samples: List[RequestSample] = []
    samples_lock = Lock()

    def _run_worker(worker_idx: int) -> None:
        sid, tok = worker_sessions[worker_idx]
        for scenario in work_buckets[worker_idx]:
            wall_started = time.monotonic()
            total_cooldown_for_req = 0.0
            rate_limit_seen = False
            retries = 0
            last_status = 0
            last_endpoint = "/api/v1/chat"
            last_body: Dict[str, Any] = {}
            pure_ms = 0.0
            err_reason: Optional[str] = None

            for attempt in range(max_retries + 1):
                pacer.acquire()
                req_started = time.monotonic()
                try:
                    last_endpoint, last_status, last_body, headers = _execute_scenario_once(
                        target, sid, tok, scenario, png_bytes,
                    )
                except Exception as exc:
                    pure_ms = (time.monotonic() - req_started) * 1000.0
                    last_status = 599
                    err_reason = type(exc).__name__
                    break
                pure_ms = (time.monotonic() - req_started) * 1000.0
                _capture_resource_snapshot()

                limited, retry_after = detect_rate_limit(last_status, last_body, headers)
                if not limited:
                    break
                rate_limit_seen = True
                if attempt >= max_retries:
                    err_reason = "rate_limit_exhausted"
                    break
                retries += 1
                total_cooldown_for_req += pacer.trigger_cooldown(retry_after_s=retry_after, attempt=attempt + 1)

            e2e_ms = (time.monotonic() - wall_started) * 1000.0
            is_fb = _is_fallback_reply(last_status, last_body)
            ok = (200 <= last_status < 300) and not is_fb and err_reason is None
            detail_err = str(last_body.get("code") or last_body.get("detail") or err_reason or "") or None
            with samples_lock:
                samples.append(
                    RequestSample(
                        scenario=scenario,
                        endpoint=last_endpoint,
                        status_code=last_status,
                        pure_latency_ms=pure_ms,
                        e2e_wall_ms=e2e_ms,
                        cooldown_wait_s=total_cooldown_for_req,
                        retries_used=retries,
                        succeeded=ok,
                        is_fallback=is_fb,
                        is_rate_limited=rate_limit_seen,
                        error_reason=None if ok else detail_err,
                    )
                )

    stage_started = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, ccu)) as pool:
        futures = [pool.submit(_run_worker, idx) for idx in range(len(work_buckets))]
        for fut in futures:
            fut.result()
    _capture_resource_snapshot()
    wall_s = max(0.001, time.monotonic() - stage_started)

    all_pure = [s.pure_latency_ms for s in samples]
    all_e2e = [s.e2e_wall_ms for s in samples]
    chat_pure = [s.pure_latency_ms for s in samples if s.endpoint == "/api/v1/chat"]
    visual_pure = [s.pure_latency_ms for s in samples if s.endpoint == "/api/v1/products/visual-search"]

    success_count = sum(1 for s in samples if s.succeeded)
    fallback_count = sum(1 for s in samples if s.is_fallback)
    error_count = sum(1 for s in samples if not s.succeeded and not s.is_fallback)
    rate_limit_hits = sum(1 for s in samples if s.is_rate_limited)
    recovered = sum(1 for s in samples if s.is_rate_limited and s.succeeded)
    db_pool_errors = sum(
        1 for s in samples if s.error_reason and any(tok in s.error_reason.lower() for tok in ("queuepool", "pool", "operationalerror"))
    )
    redis_lock_errors = sum(
        1 for s in samples if s.status_code == 409 or (s.error_reason and "session" in s.error_reason.lower())
    )

    pure_time_s = max(0.001, wall_s - pacer.total_cooldown_wait_s)
    pure_rps = success_count / pure_time_s
    effective_rpm = (success_count / wall_s) * 60.0
    total = max(1, len(samples))
    success_rate = (success_count / total) * 100.0
    fallback_rate = (fallback_count / total) * 100.0
    recovery_rate = (recovered / rate_limit_hits) * 100.0 if rate_limit_hits > 0 else 100.0

    # Extrapolate monthly capacity conservatively assuming peak hour = 30% of daily traffic across 120 active mins/day.
    p95_all = _percentile(all_pure, 0.95)
    chat_p95 = _percentile(chat_pure, 0.95)
    visual_p95 = _percentile(visual_pure, 0.95)
    sustainable_turns_per_min = max(effective_rpm, pure_rps * 60.0) if target_rpm <= 0 else effective_rpm
    monthly_turns = int(sustainable_turns_per_min * 120.0 * 28.0)
    monthly_chats = int(monthly_turns / DEFAULT_TURNS_PER_CHAT)

    notes: List[str] = []
    if success_rate < 95.0:
        notes.append(f"Success rate {success_rate:.1f}% < 95% (fallback={fallback_count}, errors={error_count})")
    if chat_p95 > 5000.0:
        notes.append(f"Chat p95 latency {chat_p95:.0f}ms exceeds 5000ms SLO")
    if visual_p95 > 25000.0:
        notes.append(f"Visual search p95 latency {visual_p95:.0f}ms exceeds 25000ms SLO")
    if peak_rss and peak_rss > 1200.0:
        notes.append(f"Peak RSS {peak_rss:.1f} MiB exceeds 1200 MiB soft budget for 2GB RAM")
    if rate_limit_hits > 0:
        notes.append(f"Hit Gemini rate limit {rate_limit_hits} times (recovered {recovered}/{rate_limit_hits})")

    if success_rate >= 98.0 and chat_p95 <= 5000.0 and db_pool_errors == 0 and (not peak_rss or peak_rss <= 1200.0):
        verdict = "PASS"
    elif success_rate >= 85.0 and db_pool_errors == 0:
        verdict = "WARN"
    else:
        verdict = "FAIL"

    return StageReport(
        stage_name=stage_name,
        ccu=ccu,
        total_requests=len(samples),
        duration_wall_s=round(wall_s, 3),
        pure_rps=round(pure_rps, 2),
        effective_rpm=round(effective_rpm, 2),
        success_count=success_count,
        fallback_count=fallback_count,
        error_count=error_count,
        rate_limit_hits=rate_limit_hits,
        recovered_after_retry=recovered,
        cooldown_wait_events=pacer.cooldown_wait_events,
        total_cooldown_wait_s=round(pacer.total_cooldown_wait_s, 2),
        success_rate_pct=round(success_rate, 2),
        fallback_rate_pct=round(fallback_rate, 2),
        retry_recovery_rate_pct=round(recovery_rate, 2),
        p50_latency_ms=round(_percentile(all_pure, 0.50), 2),
        p95_latency_ms=round(p95_all, 2),
        p99_latency_ms=round(_percentile(all_pure, 0.99), 2),
        chat_p50_ms=round(_percentile(chat_pure, 0.50), 2),
        chat_p95_ms=round(chat_p95, 2),
        visual_p50_ms=round(_percentile(visual_pure, 0.50), 2),
        visual_p95_ms=round(visual_p95, 2),
        e2e_p95_ms=round(_percentile(all_e2e, 0.95), 2),
        db_pool_errors=db_pool_errors,
        redis_lock_errors=redis_lock_errors,
        idle_rss_mb=round(idle_rss, 2) if idle_rss is not None else None,
        peak_rss_mb=round(peak_rss, 2) if peak_rss else None,
        cpu_peak_pct=round(cpu_peak, 2) if cpu_peak else None,
        estimated_monthly_turns=monthly_turns,
        estimated_monthly_chat_sessions=monthly_chats,
        verdict=verdict,
        verdict_notes=notes,
    )


def format_markdown_report(
    stages: Sequence[StageReport],
    *,
    mode: str,
    environment_label: str,
) -> str:
    """Format benchmark stages into a PM/DevOps-readable Markdown capacity table."""
    lines = [
        f"# Capacity Benchmark Report ({mode})",
        "",
        f"- **Generated:** {datetime.now(timezone.utc).isoformat()}",
        f"- **Environment:** {environment_label}",
        f"- **GA4 Reference Target (28 days):** {DEFAULT_MONTHLY_WEB_SESSIONS:,} web sessions "
        f"(~{int(DEFAULT_MONTHLY_WEB_SESSIONS * DEFAULT_CHAT_CONVERSION_LOW):,}–"
        f"{int(DEFAULT_MONTHLY_WEB_SESSIONS * DEFAULT_CHAT_CONVERSION_HIGH):,} chat sessions/month)",
        "",
        "| Stage | CCU | Reqs | Success | RateLimit Hits (Recovered) | Cooldown Wait (s) | Pure p50 / p95 (ms) | Chat p95 (ms) | Visual p95 (ms) | Pure RPS | Eff RPM | Peak RSS (MiB) | Verdict |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for st in stages:
        rss_str = f"{st.peak_rss_mb:.1f}" if st.peak_rss_mb is not None else "n/a"
        lines.append(
            f"| {st.stage_name} | {st.ccu} | {st.total_requests} | {st.success_rate_pct:.1f}% | "
            f"{st.rate_limit_hits} ({st.recovered_after_retry}) | {st.total_cooldown_wait_s:.1f} | "
            f"{st.p50_latency_ms:.0f} / {st.p95_latency_ms:.0f} | {st.chat_p95_ms:.0f} | {st.visual_p95_ms:.0f} | "
            f"{st.pure_rps:.2f} | {st.effective_rpm:.1f} | {rss_str} | **{st.verdict}** |"
        )
    lines.append("")
    for st in stages:
        if st.verdict_notes:
            lines.append(f"- **{st.stage_name} notes:** " + "; ".join(st.verdict_notes))
    return "\n".join(lines)
