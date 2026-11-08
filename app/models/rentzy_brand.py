"""Persistent Rentzy brand registry shared by every application worker."""

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint

from app.models.document import Base


class RentzyBrand(Base):
    __tablename__ = "rentzy_brands"

    brand_id = Column(Integer, primary_key=True, autoincrement=False)
    name = Column(String(255), nullable=False)
    normalized_name = Column(String(255), nullable=False, index=True)
    logo_url = Column(String(1500), nullable=True)
    website_url = Column(String(1500), nullable=True)
    source_payload = Column(Text, nullable=False, default="{}")
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    source_updated_at = Column(String(100), nullable=True)
    synced_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (Index("idx_rentzy_brand_active_name", "is_active", "normalized_name"),)


class RentzyBrandAlias(Base):
    __tablename__ = "rentzy_brand_aliases"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(Integer, ForeignKey("rentzy_brands.brand_id", ondelete="CASCADE"), nullable=False, index=True)
    alias = Column(String(255), nullable=False)
    normalized_alias = Column(String(255), nullable=False, index=True)
    alias_type = Column(String(30), nullable=False, default="generated")
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("brand_id", "normalized_alias", name="uq_rentzy_brand_alias"),
        Index("idx_rentzy_alias_active_value", "is_active", "normalized_alias"),
    )


class BrandSyncState(Base):
    __tablename__ = "brand_sync_state"

    source = Column(String(100), primary_key=True)
    status = Column(String(30), nullable=False, default="idle")
    phase = Column(String(50), nullable=False, default="idle")
    brands_total = Column(Integer, nullable=False, default=0)
    brands_processed = Column(Integer, nullable=False, default=0)
    inserted = Column(Integer, nullable=False, default=0)
    updated = Column(Integer, nullable=False, default=0)
    deactivated = Column(Integer, nullable=False, default=0)
    registry_version = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
