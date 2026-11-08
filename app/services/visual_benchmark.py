"""Versioned, provider-neutral benchmark runner for catalog visual retrieval."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import math
from statistics import mean
from threading import Lock
import time
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence

import httpx

from app.db.postgres import SessionLocal
from app.models.visual_search_evaluation import (
    VisualBenchmarkResult,
    VisualBenchmarkRun,
    VisualEvaluationCase,
)
from app.services.catalog_fingerprint import catalog_fingerprint_service


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BenchmarkCandidate:
    product_id: str
    brand_id: Optional[str]
    score: float


@dataclass(frozen=True)
class BenchmarkRetrieval:
    candidates: Sequence[BenchmarkCandidate]
    decision: str = "NO_CONFIDENT_MATCH"
    decision_product_id: Optional[str] = None


class BenchmarkRetriever(Protocol):
    name: str
    version: str

    def retrieve(
        self,
        image_bytes: bytes,
        *,
        top_k: int,
        image_url: Optional[str] = None,
        product_id: Optional[str] = None,
    ) -> BenchmarkRetrieval:
        ...


class FingerprintBenchmarkRetriever:
    name = "fingerprint"
    version = "regional-perceptual-v2"

    def retrieve(
        self,
        image_bytes: bytes,
        *,
        top_k: int,
        image_url: Optional[str] = None,
        product_id: Optional[str] = None,
    ) -> BenchmarkRetrieval:
        recalled = catalog_fingerprint_service.recall_image(image_bytes, top_k=top_k)
        candidates = [
            BenchmarkCandidate(
                product_id=str(item.product.get("product_id")),
                brand_id=(
                    str(item.product.get("brand_id"))
                    if item.product.get("brand_id") is not None
                    else None
                ),
                score=max(0.0, 1.0 - (float(item.distance) / 128.0)),
            )
            for item in recalled
            if item.product.get("product_id") is not None
        ]
        verified = catalog_fingerprint_service.match_image(image_bytes)
        if verified and verified.product.get("product_id") is not None:
            return BenchmarkRetrieval(
                candidates=candidates,
                decision="EXACT_PRODUCT",
                decision_product_id=str(verified.product["product_id"]),
            )
        return BenchmarkRetrieval(candidates=candidates)


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    fraction = position - lower
    return float(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction)


def calculate_benchmark_metrics(results: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    rows = list(results)
    successful = [row for row in rows if not row.get("error")]
    positive = [row for row in successful if row.get("expected_product_id")]
    negative = [row for row in successful if not row.get("expected_product_id")]
    brand_labeled = [row for row in positive if row.get("expected_brand_id")]
    latencies = [float(row.get("latency_ms") or 0.0) for row in successful]

    exact_predictions = [row for row in successful if row.get("decision") == "EXACT_PRODUCT"]
    exact_true_positives = sum(
        1
        for row in exact_predictions
        if row.get("expected_product_id")
        and row.get("decision_product_id") == row.get("expected_product_id")
    )

    def ratio(numerator: int, denominator: int) -> float:
        return round(numerator / denominator, 4) if denominator else 0.0

    return {
        "cases_total": len(rows),
        "cases_successful": len(successful),
        "cases_failed": len(rows) - len(successful),
        "positive_cases": len(positive),
        "negative_cases": len(negative),
        "top1_accuracy": ratio(sum(bool(row.get("top1_correct")) for row in positive), len(positive)),
        "top5_recall": ratio(sum(bool(row.get("top5_correct")) for row in positive), len(positive)),
        "brand_accuracy": ratio(
            sum(bool(row.get("brand_correct")) for row in brand_labeled),
            len(brand_labeled),
        ),
        "brand_labeled_cases": len(brand_labeled),
        "no_match_accuracy": ratio(
            sum(row.get("decision") == "NO_CONFIDENT_MATCH" for row in negative),
            len(negative),
        ),
        "exact_precision": ratio(exact_true_positives, len(exact_predictions)),
        "exact_predictions": len(exact_predictions),
        "latency_ms_mean": round(mean(latencies), 2) if latencies else 0.0,
        "latency_ms_p50": round(_percentile(latencies, 0.50), 2),
        "latency_ms_p95": round(_percentile(latencies, 0.95), 2),
    }


class VisualBenchmarkService:
    def __init__(self) -> None:
        self._run_lock = Lock()
        self._status_lock = Lock()
        self._status: Dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "run_id": None,
            "retriever_name": None,
            "total_cases": 0,
            "processed_cases": 0,
            "catalog_total": 0,
            "catalog_processed": 0,
            "catalog_failed": 0,
            "candidate_images": 0,
            "candidate_products": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "last_error": None,
            "last_metrics": None,
        }

    def status(self) -> Dict[str, Any]:
        with self._status_lock:
            return dict(self._status)

    def _update_status(self, **values: Any) -> None:
        with self._status_lock:
            self._status.update(values)

    def _retriever(
        self,
        name: str,
        *,
        output_dimensionality: int,
        candidate_product_limit: int,
        images_per_product: int,
    ) -> BenchmarkRetriever:
        if name == "fingerprint":
            return FingerprintBenchmarkRetriever()
        if name == "gemini":
            from app.services.gemini_benchmark_retriever import GeminiBenchmarkRetriever

            return GeminiBenchmarkRetriever(
                output_dimensionality=output_dimensionality,
                candidate_product_limit=candidate_product_limit,
                images_per_product=images_per_product,
                progress_callback=self._update_status,
            )
        raise ValueError(f"Unsupported benchmark retriever: {name}")

    def run(
        self,
        *,
        retriever_name: str = "fingerprint",
        limit: Optional[int] = None,
        output_dimensionality: int = 768,
        candidate_product_limit: int = 100,
        images_per_product: int = 1,
    ) -> Dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            return {"success": False, "reason": "benchmark_already_running"}

        session = SessionLocal()
        run: Optional[VisualBenchmarkRun] = None
        try:
            # A process restart can leave the previous durable run marked as
            # running. Its embedding cache is still reusable, but the run
            # itself must be closed before a new attempt starts.
            stale_runs = (
                session.query(VisualBenchmarkRun)
                .filter(VisualBenchmarkRun.status == "running")
                .all()
            )
            if stale_runs:
                interrupted_at = datetime.now(timezone.utc)
                for stale_run in stale_runs:
                    stale_run.status = "interrupted"
                    stale_run.error = "Process stopped before benchmark completion"
                    stale_run.finished_at = interrupted_at
                session.commit()

            retriever = self._retriever(
                retriever_name,
                output_dimensionality=output_dimensionality,
                candidate_product_limit=candidate_product_limit,
                images_per_product=images_per_product,
            )
            query = (
                session.query(VisualEvaluationCase)
                .filter(VisualEvaluationCase.is_active.is_(True))
                .order_by(VisualEvaluationCase.created_at.asc())
            )
            if limit:
                query = query.limit(max(1, limit))
            cases = query.all()
            run = VisualBenchmarkRun(
                retriever_name=retriever.name,
                retriever_version=retriever.version,
                status="running",
                total_cases=len(cases),
            )
            session.add(run)
            session.commit()
            session.refresh(run)
            self._update_status(
                running=True,
                phase="preparing",
                run_id=run.id,
                retriever_name=retriever.name,
                total_cases=len(cases),
                processed_cases=0,
                catalog_total=0,
                catalog_processed=0,
                catalog_failed=0,
                candidate_images=0,
                candidate_products=0,
                cache_hits=0,
                cache_misses=0,
                last_error=None,
                last_metrics=None,
            )

            prepare = getattr(retriever, "prepare", None)
            if callable(prepare):
                prepare(cases)
            else:
                self._update_status(phase="evaluating_queries")

            metric_rows: List[Dict[str, Any]] = []
            with httpx.Client(timeout=20.0, follow_redirects=True) as client:
                for index, case in enumerate(cases, start=1):
                    row: Dict[str, Any] = {
                        "expected_product_id": case.expected_product_id,
                        "expected_brand_id": case.expected_brand_id,
                        "top1_correct": False,
                        "top5_correct": False,
                        "brand_correct": False,
                        "decision": "NO_CONFIDENT_MATCH",
                        "decision_product_id": None,
                        "latency_ms": 0.0,
                        "error": None,
                    }
                    candidates: Sequence[BenchmarkCandidate] = ()
                    started = time.perf_counter()
                    try:
                        response = client.get(case.query_image_url)
                        response.raise_for_status()
                        retrieval = retriever.retrieve(
                            response.content,
                            top_k=20,
                            image_url=case.query_image_url,
                            product_id=case.expected_product_id,
                        )
                        provider = getattr(retriever, "provider", None)
                        if provider is not None:
                            self._update_status(
                                cache_hits=getattr(provider, "cache_hits", 0),
                                cache_misses=getattr(provider, "cache_misses", 0),
                            )
                        candidates = retrieval.candidates
                        product_ids = [candidate.product_id for candidate in candidates]
                        brand_ids = [candidate.brand_id for candidate in candidates]
                        row.update(
                            decision=retrieval.decision,
                            decision_product_id=retrieval.decision_product_id,
                            top1_correct=bool(
                                case.expected_product_id and product_ids[:1] == [case.expected_product_id]
                            ),
                            top5_correct=bool(case.expected_product_id in product_ids[:5]),
                            brand_correct=bool(
                                case.expected_brand_id and brand_ids[:1] == [case.expected_brand_id]
                            ),
                        )
                    except Exception as exc:
                        row["error"] = str(exc)
                        logger.warning(
                            "[VisualBenchmark:CaseError] Case=%s URL=%s Error=%s",
                            case.id,
                            case.query_image_url,
                            exc,
                        )
                    row["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
                    metric_rows.append(row)
                    session.add(
                        VisualBenchmarkResult(
                            run_id=run.id,
                            case_id=case.id,
                            expected_product_id=case.expected_product_id,
                            expected_brand_id=case.expected_brand_id,
                            predicted_product_ids_json=json.dumps(
                                [candidate.product_id for candidate in candidates],
                                ensure_ascii=False,
                            ),
                            predicted_brand_ids_json=json.dumps(
                                [candidate.brand_id for candidate in candidates],
                                ensure_ascii=False,
                            ),
                            decision=row["decision"],
                            decision_product_id=row["decision_product_id"],
                            top1_correct=row["top1_correct"],
                            top5_correct=row["top5_correct"],
                            brand_correct=row["brand_correct"],
                            latency_ms=row["latency_ms"],
                            error=row["error"],
                        )
                    )
                    run.processed_cases = index
                    session.commit()
                    self._update_status(processed_cases=index)

            metrics = calculate_benchmark_metrics(metric_rows)
            confidence_calibrated = retriever_name != "gemini"
            if not confidence_calibrated:
                # Gemini benchmark first measures recall/ranking. Exact and
                # no-match thresholds are learned only after score analysis.
                metrics["exact_precision"] = None
                metrics["no_match_accuracy"] = None
            metrics.update(
                {
                    "retriever_name": retriever.name,
                    "retriever_version": retriever.version,
                    "candidate_product_limit": candidate_product_limit,
                    "images_per_product": images_per_product,
                    "output_dimensionality": (
                        output_dimensionality if retriever_name == "gemini" else None
                    ),
                    "candidate_images": self.status().get("candidate_images", 0),
                    "candidate_products": self.status().get("candidate_products", 0),
                    "embedding_cache_hits": self.status().get("cache_hits", 0),
                    "embedding_cache_misses": self.status().get("cache_misses", 0),
                    "confidence_calibrated": confidence_calibrated,
                }
            )
            run.status = "complete"
            run.metrics_json = json.dumps(metrics, ensure_ascii=False)
            run.finished_at = datetime.now(timezone.utc)
            session.commit()
            self._update_status(running=False, phase="complete", last_metrics=metrics)
            logger.info("[VisualBenchmark:Done] Run=%s Metrics=%s", run.id, metrics)
            return {"success": True, "run_id": run.id, "metrics": metrics}
        except Exception as exc:
            session.rollback()
            if run is not None:
                run.status = "error"
                run.error = str(exc)
                run.finished_at = datetime.now(timezone.utc)
                session.add(run)
                session.commit()
            self._update_status(running=False, phase="error", last_error=str(exc))
            logger.exception("[VisualBenchmark:Error] %s", exc)
            return {"success": False, "error": str(exc)}
        finally:
            session.close()
            self._run_lock.release()


visual_benchmark_service = VisualBenchmarkService()
