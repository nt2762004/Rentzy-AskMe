"""Gemini image retrieval adapter used only by the labelled benchmark runner."""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx
import numpy as np

from app.core.config import settings
from app.db.postgres import SessionLocal
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.visual_embedding_store import GeminiCachedEmbeddingProvider
from app.services.visual_benchmark import BenchmarkCandidate, BenchmarkRetrieval


logger = logging.getLogger(__name__)


class GeminiBenchmarkRetriever:
    name = "gemini"

    def __init__(
        self,
        *,
        output_dimensionality: int,
        candidate_product_limit: int,
        images_per_product: int,
        progress_callback: Optional[Callable[..., None]] = None,
    ) -> None:
        if output_dimensionality not in {768, 1536, 3072}:
            raise ValueError("Gemini benchmark dimension must be 768, 1536, or 3072")
        self.output_dimensionality = output_dimensionality
        self.candidate_product_limit = max(1, candidate_product_limit)
        self.images_per_product = max(1, min(6, images_per_product))
        self.preprocessing_version = "full-v1"
        self.provider = GeminiCachedEmbeddingProvider(
            output_dimensionality=output_dimensionality,
            preprocessing_version=self.preprocessing_version,
        )
        self.progress_callback = progress_callback
        self._matrix: Optional[np.ndarray] = None
        self._metadata: List[Tuple[str, Optional[str]]] = []

    @property
    def version(self) -> str:
        return (
            f"{settings.EMBEDDING_MODEL_NAME}:dim{self.output_dimensionality}:"
            f"{self.preprocessing_version}:pool{self.candidate_product_limit}:"
            f"images{self.images_per_product}"
        )

    @staticmethod
    def _download(client: httpx.Client, url: str) -> bytes:
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                response = client.get(url)
                response.raise_for_status()
                if len(response.content) < 500:
                    raise ValueError("image_too_small")
                return response.content
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.4 * (2 ** attempt))
        raise RuntimeError(str(last_error or "image download failed"))

    def _candidate_rows(self, cases: Sequence[Any]) -> List[Dict[str, Any]]:
        expected_ids = {
            str(case.expected_product_id)
            for case in cases
            if case.expected_product_id is not None
        }
        session = SessionLocal()
        try:
            rows = (
                session.query(ProductVisualFingerprint)
                .filter(ProductVisualFingerprint.is_active.is_(True))
                .all()
            )
            by_product: Dict[str, List[Dict[str, Any]]] = {}
            for row in rows:
                product_id = str(row.product_id)
                by_product.setdefault(product_id, []).append(
                    {
                        "product_id": product_id,
                        "brand_id": str(row.brand_id) if row.brand_id is not None else None,
                        "image_url": row.image_url,
                        "image_role": row.image_role,
                    }
                )
        finally:
            session.close()

        missing_expected = sorted(expected_ids - set(by_product))
        if missing_expected:
            logger.warning(
                "[GeminiBenchmark:MissingExpectedProducts] Count=%d Samples=%s",
                len(missing_expected),
                missing_expected[:10],
            )

        expected_order = sorted(expected_ids & set(by_product))
        distractors = sorted(
            (product_id for product_id in by_product if product_id not in expected_ids),
            key=lambda product_id: hashlib.sha256(product_id.encode("utf-8")).hexdigest(),
        )
        product_limit = max(self.candidate_product_limit, len(expected_order))
        selected_ids = (expected_order + distractors)[:product_limit]
        selected_rows: List[Dict[str, Any]] = []
        for product_id in selected_ids:
            product_rows = sorted(
                by_product[product_id],
                key=lambda row: (
                    0 if row["image_role"] == "primary" else 1,
                    row["image_url"],
                ),
            )
            selected_rows.extend(product_rows[: self.images_per_product])
        return selected_rows

    def prepare(self, cases: Sequence[Any]) -> None:
        rows = self._candidate_rows(cases)
        vectors: List[np.ndarray] = []
        metadata: List[Tuple[str, Optional[str]]] = []
        processed = 0
        failed = 0
        if self.progress_callback:
            self.progress_callback(
                phase="embedding_catalog",
                catalog_total=len(rows),
                catalog_processed=0,
                catalog_failed=0,
            )
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            for row in rows:
                try:
                    image_bytes = self._download(client, row["image_url"])
                    vector = self.provider.embed(
                        image_bytes,
                        image_url=row["image_url"],
                        product_id=row["product_id"],
                        priority="background",
                    )
                    vectors.append(vector)
                    metadata.append((row["product_id"], row["brand_id"]))
                except Exception as exc:
                    failed += 1
                    logger.warning(
                        "[GeminiBenchmark:CatalogImageError] Product=%s URL=%s Error=%s",
                        row["product_id"],
                        row["image_url"],
                        exc,
                    )
                processed += 1
                if self.progress_callback:
                    self.progress_callback(
                        catalog_processed=processed,
                        catalog_failed=failed,
                        cache_hits=self.provider.cache_hits,
                        cache_misses=self.provider.cache_misses,
                    )
        if not vectors:
            raise RuntimeError("Gemini benchmark candidate pool has no usable catalog images")
        self._matrix = np.stack(vectors).astype(np.float32, copy=False)
        self._metadata = metadata
        if self.progress_callback:
            self.progress_callback(
                phase="evaluating_queries",
                candidate_images=len(metadata),
                candidate_products=len({item[0] for item in metadata}),
            )

    def retrieve(
        self,
        image_bytes: bytes,
        *,
        top_k: int,
        image_url: Optional[str] = None,
        product_id: Optional[str] = None,
    ) -> BenchmarkRetrieval:
        if self._matrix is None:
            raise RuntimeError("Gemini benchmark retriever is not prepared")
        query = self.provider.embed(
            image_bytes,
            image_url=image_url,
            product_id=product_id,
        )
        similarities = self._matrix @ query
        best_by_product: Dict[str, BenchmarkCandidate] = {}
        for index, score in enumerate(similarities.tolist()):
            candidate_product_id, brand_id = self._metadata[index]
            current = best_by_product.get(candidate_product_id)
            if current is None or score > current.score:
                best_by_product[candidate_product_id] = BenchmarkCandidate(
                    product_id=candidate_product_id,
                    brand_id=brand_id,
                    score=float(score),
                )
        ranked = sorted(best_by_product.values(), key=lambda item: item.score, reverse=True)
        return BenchmarkRetrieval(
            candidates=ranked[: max(1, top_k)],
            decision="UNSCALIBRATED",
            decision_product_id=None,
        )
