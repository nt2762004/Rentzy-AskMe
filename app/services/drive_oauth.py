"""One personal-Google-Drive connection, owned by the named primary admin."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from google.oauth2.credentials import Credentials
from sqlalchemy import func, select

from app.core.config import settings
from app.core.token_store import security_token_store
from app.db.postgres import SessionLocal, engine
from app.models.admin_account import AdminAccount, DriveConnection
from app.models.consultation_export import ConsultationExport

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = ("openid", "email", DRIVE_SCOPE)
FOLDER_NAME = "Rentzy - Tu van chatbot"


def configured() -> bool:
    if not all((settings.GOOGLE_OAUTH_CLIENT_ID, settings.GOOGLE_OAUTH_CLIENT_SECRET,
                settings.GOOGLE_OAUTH_REDIRECT_URI, settings.GOOGLE_DRIVE_ALLOWED_EMAIL,
                settings.GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY)):
        return False
    if settings.is_production and not settings.GOOGLE_OAUTH_REDIRECT_URI.startswith("https://"):
        return False
    try:
        _cipher()
    except (ValueError, TypeError):
        return False
    return True


def _cipher() -> Fernet:
    return Fernet(str(settings.GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY or "").encode())


def _connection(db):
    return db.get(DriveConnection, "primary")


def ready() -> bool:
    if not configured() or (settings.is_production and engine.dialect.name != "postgresql"):
        return False
    try:
        with SessionLocal() as db:
            row = _connection(db)
            return bool(row and row.status == "connected" and row.encrypted_refresh_token and row.folder_id)
    except Exception:
        return False


def status_for(account: AdminAccount) -> dict:
    try:
        with SessionLocal() as db:
            row = _connection(db)
            pending = db.scalar(select(func.count()).select_from(ConsultationExport)
                                .where(ConsultationExport.revision > ConsultationExport.synced_revision)) or 0
            sync_error = db.scalar(select(ConsultationExport.last_error)
                                   .where(ConsultationExport.last_error.is_not(None),
                                          ConsultationExport.revision > ConsultationExport.synced_revision)
                                   .order_by(ConsultationExport.next_attempt_at.desc()).limit(1))
            return {"configured": configured(), "connected": bool(row and row.status == "connected" and configured()),
                    "status": row.status if row else "disconnected",
                    "google_email": row.google_email if row else None,
                    "last_error": row.last_error if row else None,
                    "last_sync_error": sync_error,
                    "pending_exports": pending,
                    "can_manage": account.role == "owner"}
    except Exception:
        return {"configured": configured(), "connected": False, "status": "unavailable",
                "google_email": None, "last_error": "database_unavailable", "last_sync_error": None,
                "pending_exports": None,
                "can_manage": account.role == "owner"}


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def begin(account: AdminAccount, admin_token: str) -> tuple[str, str]:
    if (account.role != "owner" or not configured()
            or security_token_store.resolve("admin", admin_token) != account.id
            or not security_token_store.touch_admin_session(admin_token, settings.ADMIN_SESSION_IDLE_SECONDS)):
        raise ValueError("Drive OAuth is unavailable")
    with SessionLocal() as db:
        legacy_files = db.scalar(select(func.count()).select_from(ConsultationExport)
                                 .where(ConsultationExport.drive_file_id.is_not(None))) or 0
        if legacy_files and not _connection(db):
            raise ValueError("Existing Drive file IDs require migration review before switching accounts")
    verifier = secrets.token_urlsafe(48)
    cookie_nonce = secrets.token_urlsafe(32)
    payload = json.dumps({"account_id": account.id,
                          "admin_token_digest": hashlib.sha256(admin_token.encode()).hexdigest(),
                          "verifier": verifier,
                          "nonce_hash": hashlib.sha256(cookie_nonce.encode()).hexdigest()})
    state = security_token_store.issue("drive_oauth_state", payload, 600)
    params = {"client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
              "redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
              "response_type": "code", "scope": " ".join(SCOPES),
              "access_type": "offline", "prompt": "consent select_account",
              "state": state, "code_challenge": _challenge(verifier),
              "code_challenge_method": "S256"}
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), cookie_nonce


def _credentials(refresh_token: str) -> Credentials:
    return Credentials(token=None, refresh_token=refresh_token,
                       token_uri="https://oauth2.googleapis.com/token",
                       client_id=settings.GOOGLE_OAUTH_CLIENT_ID,
                       client_secret=settings.GOOGLE_OAUTH_CLIENT_SECRET,
                       scopes=[DRIVE_SCOPE])


def _build_drive(credentials):
    from googleapiclient.discovery import build
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def drive_client():
    with SessionLocal() as db:
        row = _connection(db)
        if not row or row.status != "connected":
            raise RuntimeError("Google Drive is not connected")
        refresh_token = _cipher().decrypt(row.encrypted_refresh_token.encode()).decode()
    return _build_drive(_credentials(refresh_token))


def folder_id() -> str:
    with SessionLocal() as db:
        row = _connection(db)
        if not row or row.status != "connected":
            raise RuntimeError("Google Drive is not connected")
        return row.folder_id


def _ensure_folder(drive) -> str:
    q = "trashed = false and mimeType = 'application/vnd.google-apps.folder' and appProperties has { key='rentzy_consultation_folder' and value='true' }"
    found = drive.files().list(q=q, fields="files(id)", pageSize=1).execute().get("files", [])
    if found:
        return found[0]["id"]
    result = drive.files().create(body={"name": FOLDER_NAME,
                                        "mimeType": "application/vnd.google-apps.folder",
                                        "appProperties": {"rentzy_consultation_folder": "true"}},
                                  fields="id").execute()
    return result["id"]


def finish(state: str, cookie_nonce: str, code: str) -> str:
    raw = security_token_store.consume("drive_oauth_state", state)
    if not raw or not cookie_nonce or not code:
        raise ValueError("Invalid or expired OAuth state")
    payload = json.loads(raw)
    if not hmac.compare_digest(payload["nonce_hash"], hashlib.sha256(cookie_nonce.encode()).hexdigest()):
        raise ValueError("OAuth browser session mismatch")
    if (security_token_store.resolve_digest("admin", payload.get("admin_token_digest", "")) != payload["account_id"]
            or not security_token_store.touch_admin_session_digest(
                payload.get("admin_token_digest", ""), settings.ADMIN_SESSION_IDLE_SECONDS)):
        raise ValueError("Admin session expired during OAuth")
    with SessionLocal() as db:
        account = db.get(AdminAccount, payload["account_id"])
        if not account or not account.active or account.role != "owner":
            raise ValueError("Drive manager is no longer active")
    response = httpx.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
        "redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
        "grant_type": "authorization_code", "code_verifier": payload["verifier"]}, timeout=15)
    response.raise_for_status()
    tokens = response.json()
    refresh_token = tokens.get("refresh_token")
    if not refresh_token or not tokens.get("id_token"):
        raise ValueError("Google did not return an offline refresh token or identity")
    identity = id_token.verify_oauth2_token(tokens["id_token"], GoogleRequest(), settings.GOOGLE_OAUTH_CLIENT_ID)
    email = str(identity.get("email") or "").lower()
    if not identity.get("email_verified") or email != str(settings.GOOGLE_DRIVE_ALLOWED_EMAIL).strip().lower():
        raise ValueError("This Google account is not allowed for Rentzy Drive export")
    granted = set(str(tokens.get("scope") or "").split())
    if DRIVE_SCOPE not in granted:
        raise ValueError("Google Drive file permission was not granted")
    drive = _build_drive(Credentials(token=tokens["access_token"],
                  refresh_token=refresh_token, token_uri="https://oauth2.googleapis.com/token",
                  client_id=settings.GOOGLE_OAUTH_CLIENT_ID,
                  client_secret=settings.GOOGLE_OAUTH_CLIENT_SECRET,
                  scopes=[DRIVE_SCOPE]))
    folder = _ensure_folder(drive)
    with SessionLocal() as db:
        legacy_files = db.scalar(select(func.count()).select_from(ConsultationExport)
                                 .where(ConsultationExport.drive_file_id.is_not(None))) or 0
        existing = _connection(db)
        if legacy_files and not existing:
            raise ValueError("Existing Drive file IDs require migration review before switching accounts")
        if existing and existing.owner_account_id != account.id:
            raise ValueError("Drive connection belongs to another administrator")
        if existing and existing.google_email != email and legacy_files:
            raise ValueError("Existing Drive file IDs belong to a different Google account")
        row = existing or DriveConnection(id="primary", owner_account_id=account.id)
        row.google_email = email
        row.encrypted_refresh_token = _cipher().encrypt(refresh_token.encode()).decode()
        row.folder_id = folder
        row.status = "connected"
        row.last_error = None
        row.updated_at = datetime.now(timezone.utc)
        db.add(row)
        db.commit()
    return email


def disconnect(account: AdminAccount) -> None:
    with SessionLocal() as db:
        row = _connection(db)
        if row and row.owner_account_id != account.id:
            raise ValueError("Drive connection belongs to another administrator")
        if row:
            row.encrypted_refresh_token = ""
            row.status = "disconnected"
            row.last_error = None
            db.commit()


def mark_invalid(error: str) -> None:
    with SessionLocal() as db:
        row = _connection(db)
        if row:
            row.status = "invalid"
            row.last_error = error[:100]
            db.commit()
