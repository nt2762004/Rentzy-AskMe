"""Shared, content-addressed Gemini image embedding storage.

The store is intentionally independent from the retrieval backend.  Both the
offline benchmark and the production NumPy matrix use the same normalized
vectors, keyed by image content and an explicit model/preprocessing version.
"""

from __future__ import annotations

import hashlib
import logging
import random
import time
from dataclasses import dataclass
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import numpy as np
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.config import settings
from app.db.postgres import SessionLocal
from app.models.visual_search_evaluation import VisualEmbeddingCache
from app.services.embedder import embedding_service
from app.services.embedding_errors import (
    EmbeddingQuotaExhausted,
    raise_for_embedding_quota,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingVisualEmbedding:
    content_sha256: str
    vector: np.ndarray
    image_url: Optional[str] = None
    product_id: Optional[str] = None


class GeminiCachedEmbeddingProvider:
    """Generate normalized image vectors and persist them in PostgreSQL."""

    def __init__(
        self,
        *,
        output_dimensionality: int,
        preprocessing_version: str = "full-v1",
    ) -> None:
        self.output_dimensionality = int(output_dimensionality)
        self.preprocessing_version = str(preprocessing_version)
        self.cache_hits = 0
        self.cache_misses = 0

    @property
    def model_name(self) -> str:
        return settings.EMBEDDING_MODEL_NAME

    @staticmethod
    def content_sha256(image_bytes: bytes) -> str:
        return hashlib.sha256(image_bytes).hexdigest()

    def decode(self, payload: bytes) -> np.ndarray:
        vector = np.frombuffer(payload, dtype="<f4")
        if vector.size != self.output_dimensionality:
            raise ValueError(
                f"cached embedding dimension={vector.size}, expected={self.output_dimensionality}"
            )
        normalized = np.array(vector, dtype=np.float32, copy=True)
        norm = float(np.linalg.norm(normalized))
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("cached embedding is zero or non-finite")
        normalized /= norm
        return normalized

    @staticmethod
    def normalize(vector: Sequence[float]) -> np.ndarray:
        array = np.asarray(vector, dtype=np.float32)
        norm = float(np.linalg.norm(array))
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("Gemini returned an invalid zero/non-finite embedding")
        return array / norm

    @staticmethod
    def _chunks(values: Sequence[str], size: int = 500) -> Iterable[Sequence[str]]:
        for offset in range(0, len(values), max(1, size)):
            yield values[offset:offset + max(1, size)]

    def load_many(self, content_hashes: Sequence[str]) -> Dict[str, np.ndarray]:
        """Load vectors with a bounded number of PostgreSQL round trips."""
        return dict(self.iter_many(content_hashes))

    def existing_hashes(self, content_hashes: Sequence[str]) -> set[str]:
        """Find valid cached vectors without decoding them into process memory."""
        from sqlalchemy import func

        unique_hashes = list(dict.fromkeys(str(item) for item in content_hashes if item))
        if not unique_hashes:
            return set()
        found: set[str] = set()
        session = SessionLocal()
        try:
            for hash_chunk in self._chunks(unique_hashes):
                rows = (
                    session.query(VisualEmbeddingCache.content_sha256)
                    .filter(
                        VisualEmbeddingCache.content_sha256.in_(hash_chunk),
                        VisualEmbeddingCache.model_name == self.model_name,
                        VisualEmbeddingCache.output_dimensionality == self.output_dimensionality,
                        VisualEmbeddingCache.preprocessing_version == self.preprocessing_version,
                        func.length(VisualEmbeddingCache.vector_blob) == self.output_dimensionality * 4,
                    )
                    .all()
                )
                found.update(str(row[0]) for row in rows)
            return found
        finally:
            session.close()

    def iter_many(
        self,
        content_hashes: Sequence[str],
    ) -> Iterator[Tuple[str, np.ndarray]]:
        """Yield cached vectors in bounded batches without retaining ORM rows."""
        unique_hashes = list(dict.fromkeys(str(item) for item in content_hashes if item))
        if not unique_hashes:
            return
        loaded = 0
        session = SessionLocal()
        try:
            for hash_chunk in self._chunks(unique_hashes):
                rows = (
                    session.query(
                        VisualEmbeddingCache.content_sha256,
                        VisualEmbeddingCache.vector_blob,
                    )
                    .filter(
                        VisualEmbeddingCache.content_sha256.in_(hash_chunk),
                        VisualEmbeddingCache.model_name == self.model_name,
                        VisualEmbeddingCache.output_dimensionality == self.output_dimensionality,
                        VisualEmbeddingCache.preprocessing_version == self.preprocessing_version,
                    )
                    .all()
                )
                for row in rows:
                    try:
                        vector = self.decode(row.vector_blob)
                    except ValueError:
                        logger.warning(
                            "[VisualEmbeddingStore:InvalidCache] SHA=%s dimension mismatch",
                            row.content_sha256[:12],
                        )
                        continue
                    loaded += 1
                    yield row.content_sha256, vector
        finally:
            session.close()
            self.cache_hits += loaded

    def generate(self, image_bytes: bytes, *, priority: str) -> np.ndarray:
        """Call Gemini with bounded retries; this method does not touch the DB."""
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                values = embedding_service.generate_image_embedding(
                    image_bytes,
                    output_dimensionality=self.output_dimensionality,
                    max_dimension=settings.CATALOG_RETRIEVAL_MAX_IMAGE_DIMENSION,
                    priority=priority,
                )
                self.cache_misses += 1
                return self.normalize(values)
            except Exception as exc:
                last_error = exc
                message = str(exc).lower()
                raise_for_embedding_quota(exc)
                retryable = any(
                    marker in message
                    for marker in ("503", "unavailable")
                )
                if not retryable or attempt == 2:
                    raise
                time.sleep(min(12.0, (2 ** attempt) + random.uniform(0.2, 0.8)))
        raise RuntimeError(str(last_error or "embedding failed"))

    def save_many(self, items: Sequence[PendingVisualEmbedding]) -> int:
        """Persist a checkpoint batch idempotently using PostgreSQL upsert."""
        if not items:
            return 0
        mappings = [
            {
                "content_sha256": item.content_sha256,
                "model_name": self.model_name,
                "output_dimensionality": self.output_dimensionality,
                "preprocessing_version": self.preprocessing_version,
                "image_url": item.image_url,
                "product_id": str(item.product_id) if item.product_id is not None else None,
                "vector_blob": item.vector.astype("<f4", copy=False).tobytes(),
            }
            for item in items
        ]
        session = SessionLocal()
        try:
            dialect_name = session.get_bind().dialect.name
            if dialect_name == "postgresql":
                statement = postgres_insert(VisualEmbeddingCache).values(mappings)
                statement = statement.on_conflict_do_nothing(
                    constraint="uq_visual_embedding_cache_identity"
                )
            elif dialect_name == "sqlite":
                statement = sqlite_insert(VisualEmbeddingCache).values(mappings)
                statement = statement.on_conflict_do_nothing(
                    index_elements=[
                        "content_sha256",
                        "model_name",
                        "output_dimensionality",
                        "preprocessing_version",
                    ]
                )
            else:
                raise RuntimeError(
                    f"Visual embedding cache does not support SQL dialect: {dialect_name}"
                )
            result = session.execute(statement)
            session.commit()
            return max(0, int(result.rowcount or 0))
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def embed(
        self,
        image_bytes: bytes,
        *,
        image_url: Optional[str] = None,
        product_id: Optional[str] = None,
        priority: str = "online",
        persist: bool = True,
    ) -> np.ndarray:
        content_sha = self.content_sha256(image_bytes)
        cached = self.load_many([content_sha]).get(content_sha)
        if cached is not None:
            return cached
        vector = self.generate(image_bytes, priority=priority)
        if persist:
            self.save_many(
                [
                    PendingVisualEmbedding(
                        content_sha256=content_sha,
                        vector=vector,
                        image_url=image_url,
                        product_id=product_id,
                    )
                ]
            )
        return vector
