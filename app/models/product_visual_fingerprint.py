"""Persistent visual identity records derived from the live Rentzy catalog."""

from datetime import datetime, timezone
import uuid

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text, UniqueConstraint

from app.models.document import Base


class ProductVisualFingerprint(Base):
    __tablename__ = "product_visual_fingerprints"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    product_id = Column(String(100), nullable=False, index=True)
    product_name = Column(String(550), nullable=False)
    brand_id = Column(String(100), nullable=True, index=True)
    brand_name = Column(String(255), nullable=True, index=True)
    category = Column(String(255), nullable=True)
    image_url = Column(String(1500), nullable=False)
    image_role = Column(String(20), nullable=False, default="primary")
    content_sha256 = Column(String(64), nullable=False, index=True)
    perceptual_hashes = Column(Text, nullable=False)
    detail_url = Column(String(1500), nullable=True)
    primary_image_url = Column(String(1500), nullable=True)
    image_urls_json = Column(Text, nullable=False, default="[]")
    description = Column(Text, nullable=True)
    rental_price = Column(Integer, nullable=True)
    sale_price = Column(Integer, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    source_updated_at = Column(String(100), nullable=True)
    synced_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("product_id", "image_url", name="uq_product_visual_image"),
        Index("idx_visual_fingerprint_active_brand", "is_active", "brand_id"),
    )
