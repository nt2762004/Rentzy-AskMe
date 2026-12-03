"""Catalog-first visual retrieval backed by a versioned NumPy matrix."""

from __future__ import annotations

import gc
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
import numpy as np
from sqlalchemy import case, func

from app.core.config import settings
from app.core.runtime_memory import process_rss_mb
from app.db.postgres import SessionLocal
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.catalog_fingerprint import catalog_fingerprint_service
from app.services.sync_coordinator import sync_coordinator
from app.services.visual_embedding_store import (
    EmbeddingQuotaExhausted,
    GeminiCachedEmbeddingProvider,
    PendingVisualEmbedding,
)


logger = logging.getLogger(__name__)


def _rss_label() -> str:
    rss_mb = process_rss_mb()
    return f"{rss_mb:.1f}MiB" if rss_mb is not None else "unavailable"


@dataclass(frozen=True)
class CatalogVisualCandidate:
    product: Dict[str, Any]
    score: float
    rank: int
    matched_image_url: str


class CatalogVisualRetrievalService:
    """One managed encoder plus a small in-memory exact cosine index."""

    def __init__(self) -> None:
        self._sync_lock = threading.Lock()
        self._matrix_lock = threading.RLock()
        self._matrix: Optional[np.ndarray] = None
        self._metadata: Tuple[Dict[str, Any], ...] = ()
        self._status_lock = threading.Lock()
        self._phase_started = time.perf_counter()
        self._status: Dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "model_name": settings.EMBEDDING_MODEL_NAME,
            "dimension": settings.CATALOG_RETRIEVAL_DIMENSION,
            "preprocessing_version": settings.CATALOG_RETRIEVAL_PREPROCESSING_VERSION,
            "catalog_products": 0,
            "selected_products": 0,
            "images_total": 0,
            "images_processed": 0,
            "images_embedded": 0,
            "images_cached": 0,
            "images_failed": 0,
            "images_remaining": 0,
            "matrix_vectors": 0,
            "matrix_products": 0,
            "coverage": 0.0,
            "ready": False,
            "last_started_at": None,
            "last_finished_at": None,
            "last_error": None,
            "pause_reason": None,
            "resume_after": None,
            "last_result": None,
            "phase_durations_seconds": {},
            "phase_started_at": None,
            "rss_mb": process_rss_mb(),
        }

    def _provider(self) -> GeminiCachedEmbeddingProvider:
        return GeminiCachedEmbeddingProvider(
            output_dimensionality=settings.CATALOG_RETRIEVAL_DIMENSION,
            preprocessing_version=settings.CATALOG_RETRIEVAL_PREPROCESSING_VERSION,
        )

    def _update_status(self, **values: Any) -> None:
        with self._status_lock:
            phase = values.get("phase")
            if phase and phase != self._status.get("phase"):
                now = time.perf_counter()
                durations = dict(self._status.get("phase_durations_seconds") or {})
                previous = self._status.get("phase")
                if previous and previous != "idle":
                    durations[previous] = round(durations.get(previous, 0.0) + now - self._phase_started, 2)
                values.setdefault("phase_durations_seconds", durations)
                values.setdefault("phase_started_at", datetime.now(timezone.utc).isoformat())
                values.setdefault("rss_mb", process_rss_mb())
                self._phase_started = now
            self._status.update(values)

    def status(self) -> Dict[str, Any]:
        with self._status_lock:
            return dict(self._status)

    @staticmethod
    def _row_payload(row: ProductVisualFingerprint) -> Dict[str, Any]:
        return catalog_fingerprint_service.reuse_product_strings({
            "product_id": str(row.product_id),
            "name": row.product_name,
            "brand_id": str(row.brand_id) if row.brand_id is not None else None,
            "brand_name": row.brand_name,
            "brand": row.brand_name,
            "category": row.category,
            "image_url": row.image_url,
            "primary_image_url": row.primary_image_url or row.image_url,
            "detail_url": row.detail_url,
            "description": row.description or "",
            "rental_price": row.rental_price,
            "sale_price": row.sale_price,
            "content_sha256": row.content_sha256,
            "image_role": row.image_role,
        })

    @staticmethod
    def _representative_rows(
        *,
        max_products: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        session = SessionLocal()
        try:
            total_products = int(
                session.query(func.count(func.distinct(ProductVisualFingerprint.product_id)))
                .filter(ProductVisualFingerprint.is_active.is_(True))
                .scalar()
                or 0
            )
            row_rank = func.row_number().over(
                partition_by=ProductVisualFingerprint.product_id,
                order_by=(
                    case((ProductVisualFingerprint.image_role == "primary", 0), else_=1),
                    ProductVisualFingerprint.image_url,
                ),
            ).label("row_rank")
            ranked_rows = (
                session.query(
                    ProductVisualFingerprint.product_id,
                    ProductVisualFingerprint.product_name,
                    ProductVisualFingerprint.brand_id,
                    ProductVisualFingerprint.brand_name,
                    ProductVisualFingerprint.category,
                    ProductVisualFingerprint.image_url,
                    ProductVisualFingerprint.primary_image_url,
                    ProductVisualFingerprint.detail_url,
                    ProductVisualFingerprint.description,
                    ProductVisualFingerprint.rental_price,
                    ProductVisualFingerprint.sale_price,
                    ProductVisualFingerprint.content_sha256,
                    ProductVisualFingerprint.image_role,
                    row_rank,
                )
                .filter(ProductVisualFingerprint.is_active.is_(True))
                .subquery()
            )
            per_product = max(1, int(settings.CATALOG_RETRIEVAL_IMAGES_PER_PRODUCT))
            query = (
                session.query(*ranked_rows.c)
                .filter(ranked_rows.c.row_rank <= per_product)
                .order_by(ranked_rows.c.product_id, ranked_rows.c.row_rank)
            )
            if max_products is not None:
                query = query.limit(max(1, int(max_products)) * per_product)
            query = query.yield_per(max(1, int(settings.CATALOG_FINGERPRINT_LOAD_BATCH_SIZE)))
            query = query.execution_options(stream_results=True)
            selected = [CatalogVisualRetrievalService._row_payload(row) for row in query]
        finally:
            session.close()
        return selected, total_products

    def reload_from_cache(self, *, max_products: Optional[int] = None) -> Dict[str, Any]:
        try:
            return self._reload_from_cache_unchecked(max_products=max_products)
        finally:
            self._update_status(reloading=False)

    def _reload_from_cache_unchecked(self, *, max_products: Optional[int] = None) -> Dict[str, Any]:
        started = time.perf_counter()
        logger.info("[CatalogRetrieval:MatrixStart] rss=%s", _rss_label())
        rows, total_products = self._representative_rows(max_products=max_products)
        logger.info(
            "[CatalogRetrieval:Representatives] images=%d products=%d rss=%s",
            len(rows),
            len({row["product_id"] for row in rows}),
            _rss_label(),
        )
        provider = self._provider()
        indexes_by_hash: Dict[str, List[int]] = {}
        for index, row in enumerate(rows):
            indexes_by_hash.setdefault(row["content_sha256"], []).append(index)

        # Release the previous matrix before allocating its replacement on
        # small Render instances. Fingerprint lookup remains available.
        self._update_status(reloading=True)
        with self._matrix_lock:
            self._matrix = None
            self._metadata = ()
        gc.collect()
        matrix_buffer = np.empty(
            (len(rows), int(settings.CATALOG_RETRIEVAL_DIMENSION)),
            dtype=np.float32,
        )
        valid = np.zeros(len(rows), dtype=np.bool_)
        log_interval = max(1, int(settings.CATALOG_RETRIEVAL_CACHE_LOAD_LOG_INTERVAL))
        loaded_vectors = 0
        next_log_at = log_interval
        for content_sha, vector in provider.iter_many(tuple(indexes_by_hash)):
            target_indexes = indexes_by_hash.get(content_sha, ())
            for index in target_indexes:
                matrix_buffer[index] = vector
                valid[index] = True
            loaded_vectors += len(target_indexes)
            if loaded_vectors >= next_log_at:
                logger.info(
                    "[CatalogRetrieval:MatrixProgress] vectors=%d/%d rss=%s",
                    loaded_vectors,
                    len(rows),
                    _rss_label(),
                )
                while next_log_at <= loaded_vectors:
                    next_log_at += log_interval

        valid_indexes = np.flatnonzero(valid)
        if not len(valid_indexes):
            matrix = None
            metadata: Tuple[Dict[str, Any], ...] = ()
        elif len(valid_indexes) == len(rows):
            matrix = matrix_buffer
            metadata = tuple(rows)
        else:
            for target, source in enumerate(valid_indexes):
                matrix_buffer[target] = matrix_buffer[source]
            matrix = matrix_buffer[:len(valid_indexes)]
            metadata = tuple(rows[index] for index in valid_indexes.tolist())

        with self._matrix_lock:
            self._matrix = matrix
            self._metadata = metadata

        del matrix_buffer, valid, valid_indexes, indexes_by_hash
        gc.collect()

        selected_products = len({row["product_id"] for row in rows})
        matrix_products = len({row["product_id"] for row in metadata})
        coverage = (matrix_products / selected_products) if selected_products else 0.0
        complete_catalog = selected_products == total_products
        ready = bool(
            matrix is not None
            and complete_catalog
            and coverage >= settings.CATALOG_RETRIEVAL_MIN_COVERAGE
        )
        self._update_status(
            reloading=False,
            catalog_products=total_products,
            selected_products=selected_products,
            images_total=len(rows),
            images_processed=len(metadata),
            images_cached=len(metadata),
            matrix_vectors=len(metadata),
            matrix_products=matrix_products,
            coverage=round(coverage, 4),
            ready=ready,
        )
        logger.info(
            "[CatalogRetrieval:Matrix] vectors=%d products=%d/%d coverage=%.1f%% "
            "ready=%s elapsed=%.2fs rss=%s",
            len(metadata),
            matrix_products,
            total_products,
            coverage * 100.0,
            ready,
            time.perf_counter() - started,
            _rss_label(),
        )
        return self.status()

    def sync(self, *, max_products: Optional[int] = None) -> Dict[str, Any]:
        if not self._sync_lock.acquire(blocking=False):
            return {"success": False, "reason": "sync_already_running", **self.status()}
        if not sync_coordinator.claim("embedding"):
            self._sync_lock.release()
            return {"success": False, "reason": "other_sync_running", "active_sync": sync_coordinator.active()}

        started_at = datetime.now(timezone.utc).isoformat()
        self._update_status(
            running=True,
            phase="preparing",
            images_processed=0,
            images_embedded=0,
            images_failed=0,
            images_remaining=0,
            last_started_at=started_at,
            last_error=None,
            pause_reason=None,
            resume_after=None,
            last_result=None,
            phase_durations_seconds={},
        )
        try:
            prepare_started = time.perf_counter()
            rows, total_products = self._representative_rows(max_products=max_products)
            selected_products = len({row["product_id"] for row in rows})
            provider = self._provider()
            cached = provider.existing_hashes([row["content_sha256"] for row in rows])
            missing = [row for row in rows if row["content_sha256"] not in cached]
            logger.info(
                "[CatalogRetrieval:Prepare] products=%d images=%d cached=%d missing=%d elapsed=%.1fs rss=%s",
                selected_products, len(rows), len(rows) - len(missing), len(missing),
                time.perf_counter() - prepare_started, _rss_label(),
            )
            self._update_status(
                phase="embedding_catalog",
                catalog_products=total_products,
                selected_products=selected_products,
                images_total=len(rows),
                images_cached=len(rows) - len(missing),
                images_processed=len(rows) - len(missing),
            )

            cached_count = len(rows) - len(missing)
            processed = cached_count
            embedded = 0
            failed = 0
            pending: List[PendingVisualEmbedding] = []
            quota_pause: Optional[EmbeddingQuotaExhausted] = None
            checkpoint_size = max(1, settings.CATALOG_RETRIEVAL_DB_BATCH_SIZE)
            timeout = max(3.0, settings.CATALOG_RETRIEVAL_DOWNLOAD_TIMEOUT)
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                for row in missing:
                    try:
                        response = client.get(row["image_url"])
                        response.raise_for_status()
                        if len(response.content) < 500:
                            raise ValueError("image_too_small")
                        actual_sha = provider.content_sha256(response.content)
                        if actual_sha != row["content_sha256"]:
                            raise ValueError("catalog_content_sha_changed; run catalog sync first")
                        vector = provider.generate(response.content, priority="background")
                        pending.append(
                            PendingVisualEmbedding(
                                content_sha256=actual_sha,
                                vector=vector,
                                image_url=row["image_url"],
                                product_id=row["product_id"],
                            )
                        )
                        embedded += 1
                        if len(pending) >= checkpoint_size:
                            provider.save_many(pending)
                            pending.clear()
                    except EmbeddingQuotaExhausted as exc:
                        quota_pause = exc
                        if pending:
                            provider.save_many(pending)
                            pending.clear()
                        logger.warning(
                            "[CatalogRetrieval:QuotaPaused] Scope=%s RetryAfter=%s "
                            "Processed=%d/%d Embedded=%d",
                            exc.quota_scope,
                            exc.retry_after_seconds,
                            processed,
                            len(rows),
                            embedded,
                        )
                        break
                    except Exception as exc:
                        failed += 1
                        logger.warning(
                            "[CatalogRetrieval:ImageError] Product=%s URL=%s Error=%s",
                            row["product_id"],
                            row["image_url"],
                            exc,
                        )
                    processed += 1
                    self._update_status(
                        images_processed=processed,
                        images_embedded=embedded,
                        images_failed=failed,
                        images_remaining=max(0, len(rows) - processed),
                        rss_mb=process_rss_mb(),
                    )
            if pending:
                provider.save_many(pending)

            if quota_pause is not None:
                result = self.reload_from_cache(max_products=max_products)
                finished_at = datetime.now(timezone.utc)
                resume_after = (
                    finished_at + timedelta(seconds=quota_pause.retry_after_seconds)
                    if quota_pause.retry_after_seconds is not None
                    else None
                )
                cached_total = int(result.get("matrix_vectors", 0))
                paused_result = {
                    "success": False,
                    "paused": True,
                    "reason": "embedding_quota_exhausted",
                    "quota_scope": quota_pause.quota_scope,
                    "catalog_products": total_products,
                    "selected_products": selected_products,
                    "images_total": len(rows),
                    "images_cached": cached_total,
                    "images_embedded": embedded,
                    "images_failed": failed,
                    "images_remaining": max(0, len(rows) - cached_total),
                    "matrix_vectors": result.get("matrix_vectors", 0),
                    "matrix_products": result.get("matrix_products", 0),
                    "coverage": result.get("coverage", 0.0),
                    "ready": result.get("ready", False),
                    "resume_after": resume_after.isoformat() if resume_after else None,
                }
                self._update_status(
                    running=False,
                    phase="paused_quota",
                    images_embedded=embedded,
                    images_failed=failed,
                    images_remaining=paused_result["images_remaining"],
                    pause_reason="embedding_quota_exhausted",
                    resume_after=paused_result["resume_after"],
                    last_finished_at=finished_at.isoformat(),
                    last_error=None,
                    last_result=paused_result,
                )
                return {**result, **paused_result}

            with self._matrix_lock:
                matrix_unchanged = (
                    embedded == 0
                    and failed == 0
                    and len(rows) == len(self._metadata)
                    and self._matrix is not None
                    and all(left == right for left, right in zip(rows, self._metadata))
                )
            if matrix_unchanged:
                result = self.status()
                logger.info("[CatalogRetrieval:MatrixSkipped] unchanged=true rss=%s", _rss_label())
            else:
                self._update_status(phase="loading_matrix")
                result = self.reload_from_cache(max_products=max_products)
            finished_at = datetime.now(timezone.utc).isoformat()
            final_result = {
                "success": True,
                "catalog_products": total_products,
                "selected_products": selected_products,
                "images_total": len(rows),
                "images_cached": cached_count,
                "images_embedded": embedded,
                "images_failed": failed,
                "images_remaining": max(0, len(rows) - int(result.get("matrix_vectors", 0))),
                "matrix_vectors": result.get("matrix_vectors", 0),
                "matrix_products": result.get("matrix_products", 0),
                "coverage": result.get("coverage", 0.0),
                "ready": result.get("ready", False),
                "matrix_reloaded": not matrix_unchanged,
            }
            self._update_status(
                running=False,
                phase="complete",
                images_remaining=final_result["images_remaining"],
                pause_reason=None,
                resume_after=None,
                last_finished_at=finished_at,
                last_result=final_result,
            )
            logger.info("[CatalogRetrieval:SyncDone] %s", self.status())
            return {**result, **final_result}
        except Exception as exc:
            self._update_status(
                running=False,
                phase="error",
                last_finished_at=datetime.now(timezone.utc).isoformat(),
                last_error=str(exc),
            )
            logger.exception("[CatalogRetrieval:SyncError] %s", exc)
            return {"success": False, "error": str(exc), **self.status()}
        finally:
            self._sync_lock.release()
            sync_coordinator.release("embedding")

    def search(
        self,
        image_bytes: bytes,
        *,
        top_k: Optional[int] = None,
        allow_partial: bool = False,
    ) -> List[CatalogVisualCandidate]:
        if not settings.CATALOG_RETRIEVAL_ENABLED:
            return []
        snapshot = self.status()
        if snapshot.get("reloading"):
            return []
        if not snapshot.get("matrix_vectors"):
            self.reload_from_cache()
            snapshot = self.status()
        if not allow_partial and not snapshot.get("ready"):
            logger.info(
                "[CatalogRetrieval:Unavailable] matrix coverage=%.1f%%",
                float(snapshot.get("coverage") or 0.0) * 100.0,
            )
            return []

        provider = self._provider()
        started = time.perf_counter()
        # User query vectors are ephemeral and are never persisted to the
        # catalog embedding cache.
        query = provider.embed(image_bytes, priority="online", persist=False)
        with self._matrix_lock:
            matrix = self._matrix
            metadata = self._metadata
        if matrix is None or not metadata:
            return []

        similarities = matrix @ query
        best_by_product: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        for index, score in enumerate(similarities.tolist()):
            item = metadata[index]
            product_id = item["product_id"]
            current = best_by_product.get(product_id)
            if current is None or score > current[0]:
                best_by_product[product_id] = (float(score), item)
        ranked = sorted(best_by_product.values(), key=lambda item: item[0], reverse=True)
        limit = max(1, int(top_k or settings.CATALOG_RETRIEVAL_TOP_K))
        results = [
            CatalogVisualCandidate(
                product={**item, "similarity_score": round(score, 6)},
                score=score,
                rank=rank,
                matched_image_url=item["image_url"],
            )
            for rank, (score, item) in enumerate(ranked[:limit], start=1)
        ]
        logger.info(
            "[CatalogRetrieval:Search] candidates=%d top_score=%.4f latency=%.1fms",
            len(results),
            results[0].score if results else 0.0,
            (time.perf_counter() - started) * 1000.0,
        )
        return results


catalog_visual_retrieval_service = CatalogVisualRetrievalService()
