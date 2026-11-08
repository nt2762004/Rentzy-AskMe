"""Persistent labelled cases and reports for catalog visual retrieval evaluation."""

from datetime import datetime, timezone
import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)

from app.models.document import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VisualEvaluationCase(Base):
    __tablename__ = "visual_evaluation_cases"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    query_image_url = Column(String(1500), nullable=False)
    expected_product_id = Column(String(100), nullable=True, index=True)
    expected_brand_id = Column(String(100), nullable=True, index=True)
    expected_brand_name = Column(String(255), nullable=True)
    case_type = Column(String(50), nullable=False, default="catalog_original", index=True)
    source = Column(String(100), nullable=False, default="manual")
    notes = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)

    __table_args__ = (
        Index("idx_visual_eval_active_type", "is_active", "case_type"),
    )


class VisualBenchmarkRun(Base):
    __tablename__ = "visual_benchmark_runs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    retriever_name = Column(String(100), nullable=False, index=True)
    retriever_version = Column(String(100), nullable=False, default="unknown")
    status = Column(String(30), nullable=False, default="running", index=True)
    total_cases = Column(Integer, nullable=False, default=0)
    processed_cases = Column(Integer, nullable=False, default=0)
    metrics_json = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class VisualBenchmarkResult(Base):
    __tablename__ = "visual_benchmark_results"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id = Column(
        String,
        ForeignKey("visual_benchmark_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_id = Column(
        String,
        ForeignKey("visual_evaluation_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    expected_product_id = Column(String(100), nullable=True)
    expected_brand_id = Column(String(100), nullable=True)
    predicted_product_ids_json = Column(Text, nullable=False, default="[]")
    predicted_brand_ids_json = Column(Text, nullable=False, default="[]")
    decision = Column(String(40), nullable=False, default="NO_CONFIDENT_MATCH")
    decision_product_id = Column(String(100), nullable=True)
    top1_correct = Column(Boolean, nullable=False, default=False)
    top5_correct = Column(Boolean, nullable=False, default=False)
    brand_correct = Column(Boolean, nullable=False, default=False)
    latency_ms = Column(Float, nullable=False, default=0.0)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    __table_args__ = (
        Index("idx_visual_benchmark_run_case", "run_id", "case_id", unique=True),
    )


class VisualEmbeddingCache(Base):
    """Content-addressed embedding cache shared by benchmark and production recall."""

    __tablename__ = "visual_embedding_cache"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    content_sha256 = Column(String(64), nullable=False, index=True)
    model_name = Column(String(150), nullable=False)
    output_dimensionality = Column(Integer, nullable=False)
    preprocessing_version = Column(String(100), nullable=False, default="full-v1")
    image_url = Column(String(1500), nullable=True)
    product_id = Column(String(100), nullable=True, index=True)
    vector_blob = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    __table_args__ = (
        UniqueConstraint(
            "content_sha256",
            "model_name",
            "output_dimensionality",
            "preprocessing_version",
            name="uq_visual_embedding_cache_identity",
        ),
        Index(
            "idx_visual_embedding_cache_lookup",
            "model_name",
            "output_dimensionality",
            "preprocessing_version",
        ),
    )
