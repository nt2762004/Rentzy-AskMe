"""Durable, session-scoped consultation export outbox."""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, JSON, String, Text

from app.models.document import Base


def utc_now():
    return datetime.now(timezone.utc)


class ConsultationExport(Base):
    __tablename__ = "consultation_exports"

    session_id = Column(String(100), primary_key=True)
    phone = Column(String(16), nullable=False)
    name = Column(String(100), nullable=True)
    email = Column(String(255), nullable=True)
    drive_file_id = Column(String(255), nullable=True)
    snapshot = Column(JSON, nullable=True)
    revision = Column(Integer, nullable=False, default=1)
    synced_revision = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    last_activity_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
