"""Named administrators and the single website consultation Drive connection."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text

from app.models.document import Base


def utc_now():
    return datetime.now(timezone.utc)


class AdminAccount(Base):
    __tablename__ = "admin_accounts"

    id = Column(String(32), primary_key=True, default=lambda: uuid4().hex)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(Text, nullable=False)
    role = Column(String(16), nullable=False, default="member")
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class DriveConnection(Base):
    __tablename__ = "drive_connections"

    id = Column(String(16), primary_key=True, default="primary")
    owner_account_id = Column(String(32), ForeignKey("admin_accounts.id"), nullable=False)
    google_email = Column(String(255), nullable=False)
    encrypted_refresh_token = Column(Text, nullable=False)
    folder_id = Column(String(255), nullable=False)
    status = Column(String(24), nullable=False, default="connected")
    last_error = Column(String(100), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
