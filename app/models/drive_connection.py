"""The one Google Drive account used for website consultation exports."""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, String, Text

from app.models.document import Base


def utc_now():
    return datetime.now(timezone.utc)


class DriveConnection(Base):
    # New table: old admin-account-bound rows are intentionally not reused.
    __tablename__ = "personal_drive_connections"

    id = Column(String(16), primary_key=True, default="primary")
    google_email = Column(String(255), nullable=False)
    encrypted_refresh_token = Column(Text, nullable=False)
    folder_id = Column(String(255), nullable=False)
    status = Column(String(24), nullable=False, default="connected")
    last_error = Column(String(100), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
