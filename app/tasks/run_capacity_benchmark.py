"""CLI entry point to run offline concurrency or live Free-Tier paced capacity benchmarks."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import asdict
import json
import logging
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Tuple
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.services.load_benchmark import (
    HttpBenchmarkTarget,
    StageReport,
    format_markdown_report,
    run_benchmark_stage,
)

logger = logging.getLogger(__name__)


class FastApiTestClientTarget:
    """In-process ASGI benchmark target backed by FastAPI TestClient."""

    def __init__(self, app) -> None:
        self._app = app
        self._client = TestClient(self._app)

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
            data = {}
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
            data = {}
        return resp.status_code, data if isinstance(data, dict) else {}, headers

    def close(self) -> None:
        self._client.close()


def _enter_offline_mocks(stack: ExitStack, mock_delay_ms: float) -> None:
    """Stub external AI/network dependencies with bounded simulated latency for stress testing."""
    from app.api.v1 import chat as chat_api
    from app.api.v1 import products as products_api
    from app.services import classifier as classifier_mod
    from app.services import reply_writer
    from app.services import search as search_mod
    from app.services import session as session_mod
    from app.services import turn_orchestrator as turns
    from app.schemas.knowledge import ChunkMetadata, SearchResponse, SearchResultItem

    delay_s = max(0.0, float(mock_delay_ms) / 1000.0)

    def fake_llm_generate(**kwargs):
        if delay_s > 0:
            time.sleep(delay_s)
        sys_inst = str(getattr(kwargs.get("config"), "system_instruction", "") or "")
        if "tasks" in sys_inst:
            contents = json.loads(kwargs.get("contents") or "{}")
            msg = str(contents.get("user_message_untrusted") or "")
            parts = [p.strip() for p in msg.splitlines() if p.strip()] or [msg]
            return SimpleNamespace(text=json.dumps({
                "tasks": [{"text": part, "intent": "overview"} for part in parts[:4]]
            }, ensure_ascii=False))
        if "reply_segments" in sys_inst:
            return SimpleNamespace(text=json.dumps({
                "reply_segments": [{"text": "Dạ Rentzy đã kiểm tra thông tin phù hợp cho bạn ạ.", "topic": "overview"}],
                "reply_message": "Dạ Rentzy đã kiểm tra thông tin phù hợp cho bạn ạ.",
            }, ensure_ascii=False))
        if "intent" in sys_inst:
            return SimpleNamespace(text=json.dumps({
                "intent": "overview",
                "sub_intent": "membership_info",
                "confidence": 0.95,
                "need_clarification": False,
                "is_compound": False,
                "action_name": None,
                "tool_calls": [],
            }, ensure_ascii=False))
        return SimpleNamespace(text=json.dumps({"reply_message": "Dạ Rentzy hỗ trợ bạn ngay ạ."}, ensure_ascii=False))

    def fake_search_knowledge(_req):
        return SearchResponse(
            query="membership",
            total_results=1,
            results=[
                SearchResultItem(
                    chunk_id="bench-chk-1",
                    content="[Bối cảnh: Gói thuê ưu đãi]\nGói 3.900.000đ giảm 10%.",
                    score=0.92,
                    metadata=ChunkMetadata(
                        document_id="bench-doc-1",
                        document_title="Gói thuê ưu đãi Rentzy",
                        chunk_index=0,
                        record_id="BENCH-1",
                        topic="Gói thành viên",
                        updated_at="2026-12-10",
                        approver="Rentzy",
                        source_url="https://rentzy.vn/member-ship/",
                    ),
                )
            ],
        )

    def fake_visual_catalog(_payload):
        if delay_s > 0:
            time.sleep(delay_s * 1.5)
        return {
            "reply_message": "Rentzy tìm thấy mẫu tương tự.",
            "visual_result_type": "similar_match",
            "products": [{
                "product_id": "9001",
                "name": "Đầm dạ hội Rentzy",
                "category": "dress",
                "similarity_score": 0.87,
                "rental_price": 450000,
                "available_sizes": ["S", "M"],
                "is_coming": False,
                "availability_status": "available",
                "primary_image_url": "https://img.rentzy.vn/demo.jpg",
            }],
        }

    stack.enter_context(patch.object(settings, "SESSION_AUTH_ENFORCED", False))
    stack.enter_context(patch.object(session_mod.session_service, "_redis_client", None))
    stack.enter_context(patch.object(reply_writer.llm_service, "generate_content", side_effect=fake_llm_generate))
    stack.enter_context(patch.object(classifier_mod.llm_service, "generate_content", side_effect=fake_llm_generate))
    stack.enter_context(patch.object(turns.llm_service, "generate_content", side_effect=fake_llm_generate))
    stack.enter_context(patch.object(search_mod.search_service, "search_knowledge", side_effect=fake_search_knowledge))
    stack.enter_context(patch.object(products_api, "run_catalog_agent", side_effect=fake_visual_catalog))
    stack.enter_context(patch.object(chat_api, "enqueue_update", lambda *_, **__: None))
    stack.enter_context(patch.object(products_api, "enqueue_update", lambda *_, **__: None))
    stack.enter_context(patch.object(session_mod.SessionService, "_init_redis", lambda self: None))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run Rentzy capacity and Free-Tier paced benchmarks.")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Target server base URL for live mode")
    parser.add_argument("--ccu", default="5,15,30", help="Comma-separated CCU stages (offline) or single CCU (live)")
    parser.add_argument("--requests-per-stage", type=int, default=40, help="Requests per CCU stage in offline mode")
    parser.add_argument("--total-requests", type=int, default=20, help="Total paced requests in live mode")
    parser.add_argument("--target-rpm", type=float, default=8.0, help="Client pacing limit for live mode (0 = unlimited)")
    parser.add_argument("--cooldown-seconds", type=float, default=65.0, help="Sleep window when Gemini Free Tier 429 occurs")
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--mock-llm-delay-ms", type=float, default=120.0)
    parser.add_argument("--docker-container", default="", help="Optional running container name for docker stats telemetry")
    parser.add_argument("--no-visual", action="store_true", help="Exclude visual-search requests from the workload mix")
    parser.add_argument("--output-json", default="")
    parser.add_argument("--output-md", default="")
    args = parser.parse_args(argv)

    ccu_levels = [max(1, int(x.strip())) for x in args.ccu.split(",") if x.strip()]
    stages: List[StageReport] = []

    if args.mode == "offline":
        from app.main import app as fastapi_app

        with ExitStack() as stack:
            _enter_offline_mocks(stack, args.mock_llm_delay_ms)
            target = FastApiTestClientTarget(fastapi_app)
            try:
                for ccu in ccu_levels:
                    stages.append(
                        run_benchmark_stage(
                            target,
                            stage_name=f"offline-ccu-{ccu}",
                            ccu=ccu,
                            total_requests=args.requests_per_stage,
                            target_rpm=0.0,
                            cooldown_seconds=args.cooldown_seconds,
                            max_retries=args.max_retries,
                            include_visual=not args.no_visual,
                        )
                    )
            finally:
                target.close()
        env_label = f"In-process ASGI (mock AI delay={args.mock_llm_delay_ms:.0f}ms)"
    else:
        target = HttpBenchmarkTarget(args.base_url)
        try:
            live_ccu = ccu_levels[0]
            stages.append(
                run_benchmark_stage(
                    target,
                    stage_name=f"live-paced-ccu-{live_ccu}",
                    ccu=live_ccu,
                    total_requests=args.total_requests,
                    target_rpm=args.target_rpm,
                    cooldown_seconds=args.cooldown_seconds,
                    max_retries=args.max_retries,
                    include_visual=not args.no_visual,
                    docker_container=args.docker_container or None,
                )
            )
        finally:
            target.close()
        env_label = f"Live HTTP ({args.base_url})" + (f" [Docker: {args.docker_container}]" if args.docker_container else "")

    md = format_markdown_report(stages, mode=args.mode, environment_label=env_label)
    print(md)

    if args.output_json:
        Path(args.output_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output_json).write_text(
            json.dumps([asdict(stage) for stage in stages], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if args.output_md:
        Path(args.output_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output_md).write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
