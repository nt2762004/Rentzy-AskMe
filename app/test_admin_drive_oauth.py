"""Offline security regression tests for named admins and personal Drive OAuth."""

import hashlib
import json
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import auth as admin_auth
from app.api.v1.admin_drive import router as drive_router
from app.api.v1 import auth as auth_api
from app.models.admin_account import AdminAccount, DriveConnection
from app.models.consultation_export import ConsultationExport
from app.models.document import Base
from app.services import drive_oauth
from app.services.admin_accounts import check_password, hash_password
from app.services import admin_accounts
from app.core.token_store import SecurityTokenStore


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(drive_oauth, "SessionLocal", factory)
    monkeypatch.setattr(admin_auth, "SessionLocal", factory)
    monkeypatch.setattr(drive_oauth, "engine", engine)
    with factory() as session:
        owner = AdminAccount(id="owner-id", email="a@rentzy.vn", password_hash=hash_password("a strong password 123"), role="owner")
        member = AdminAccount(id="member-id", email="b@rentzy.vn", password_hash=hash_password("another strong password 123"), role="member")
        session.add_all((owner, member))
        session.commit()
    return factory


def _account(factory, account_id):
    with factory() as session:
        account = session.get(AdminAccount, account_id)
        session.expunge(account)
        return account


def _oauth_settings(monkeypatch):
    values = {"GOOGLE_OAUTH_CLIENT_ID": "client-id", "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
              "GOOGLE_OAUTH_REDIRECT_URI": "https://rentzy.example/api/v1/admin/drive/oauth/callback",
              "GOOGLE_DRIVE_ALLOWED_EMAIL": "drive-a@gmail.com",
              "GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode()}
    for key, value in values.items():
        monkeypatch.setattr(drive_oauth.settings, key, value)


def test_named_admin_token_and_owner_boundary(db, monkeypatch):
    assert check_password("a strong password 123", _account(db, "owner-id").password_hash)
    tokens = {"owner-token": "owner-id", "member-token": "member-id", "legacy-token": "admin"}
    monkeypatch.setattr(admin_auth.security_token_store, "resolve", lambda _, token: tokens.get(token))
    monkeypatch.setattr(admin_auth.security_token_store, "touch_admin_session", lambda *_: True)
    assert admin_auth.require_drive_owner("Bearer owner-token").id == "owner-id"
    with pytest.raises(HTTPException) as forbidden:
        admin_auth.require_drive_owner("Bearer member-token")
    assert forbidden.value.status_code == 403
    assert admin_auth.get_admin_account_by_token("legacy-token") is None
    with db() as session:
        session.get(AdminAccount, "member-id").active = False
        session.commit()
    assert admin_auth.get_admin_account_by_token("member-token") is None


def test_first_owner_claim_is_one_time(db, monkeypatch):
    monkeypatch.setattr(admin_accounts, "SessionLocal", db)
    monkeypatch.setattr(admin_accounts, "engine", db.kw["bind"])
    assert admin_accounts.create_first_owner("new@rentzy.vn", "bootstrap password 123") is None
    with db() as session:
        assert session.query(AdminAccount).count() == 2


def test_member_admin_logout_does_not_disconnect_drive(db, monkeypatch):
    with db() as session:
        session.add(DriveConnection(id="primary", owner_account_id="owner-id",
                                    google_email="drive-a@gmail.com", encrypted_refresh_token="encrypted",
                                    folder_id="folder-one", status="connected"))
        session.commit()
    revoked = []
    monkeypatch.setattr(auth_api, "revoke_admin_token", lambda token: revoked.append(token))
    assert auth_api.admin_logout("Bearer member-token")["success"]
    assert revoked == ["member-token"]
    with db() as session:
        assert session.get(DriveConnection, "primary").status == "connected"


def test_oauth_state_browser_binding_email_and_encryption(db, monkeypatch):
    _oauth_settings(monkeypatch)
    monkeypatch.setattr(drive_oauth.security_token_store, "resolve", lambda _, token: "owner-id" if token == "owner-token" else None)
    monkeypatch.setattr(drive_oauth.security_token_store, "resolve_digest", lambda *_: "owner-id")
    monkeypatch.setattr(drive_oauth.security_token_store, "touch_admin_session", lambda *_: True)
    monkeypatch.setattr(drive_oauth.security_token_store, "touch_admin_session_digest", lambda *_: True)
    states = {}
    monkeypatch.setattr(drive_oauth.security_token_store, "issue", lambda _, payload, ttl: states.setdefault("state-one", payload) and "state-one")
    monkeypatch.setattr(drive_oauth.security_token_store, "consume", lambda _, state: states.pop(state, None))
    monkeypatch.setattr(drive_oauth, "_ensure_folder", lambda _: "folder-one")
    monkeypatch.setattr(drive_oauth, "_build_drive", lambda *args, **kwargs: object())
    class TokenResponse:
        def raise_for_status(self): pass
        def json(self):
            return {"access_token": "short-lived", "refresh_token": "secret-refresh",
                    "id_token": "signed-id", "scope": drive_oauth.DRIVE_SCOPE}
    monkeypatch.setattr(drive_oauth.httpx, "post", lambda *args, **kwargs: TokenResponse())
    monkeypatch.setattr(drive_oauth.id_token, "verify_oauth2_token",
                        lambda *args: {"email": "drive-a@gmail.com", "email_verified": True})
    owner = _account(db, "owner-id")
    with pytest.raises(ValueError):
        drive_oauth.begin(_account(db, "member-id"), "owner-token")
    url, nonce = drive_oauth.begin(owner, "owner-token")
    assert parse_qs(urlparse(url).query)["code_challenge_method"] == ["S256"]
    assert drive_oauth.DRIVE_SCOPE in parse_qs(urlparse(url).query)["scope"][0]
    with pytest.raises(ValueError):
        drive_oauth.finish("state-one", "wrong-browser", "code")
    assert states == {}
    _, nonce = drive_oauth.begin(owner, "owner-token")
    assert drive_oauth.finish("state-one", nonce, "code") == "drive-a@gmail.com"
    with db() as session:
        row = session.get(DriveConnection, "primary")
        assert row.encrypted_refresh_token != "secret-refresh"
        assert Fernet(drive_oauth.settings.GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY.encode()).decrypt(
            row.encrypted_refresh_token.encode()) == b"secret-refresh"
    with pytest.raises(ValueError):
        drive_oauth.finish("state-one", nonce, "code")
    drive_oauth.disconnect(owner)
    assert not drive_oauth.ready()
    with db() as session:
        assert session.get(DriveConnection, "primary").encrypted_refresh_token == ""


def test_existing_service_account_file_blocks_initial_switch(db, monkeypatch):
    _oauth_settings(monkeypatch)
    monkeypatch.setattr(drive_oauth.security_token_store, "resolve", lambda *_: "owner-id")
    monkeypatch.setattr(drive_oauth.security_token_store, "touch_admin_session", lambda *_: True)
    with db() as session:
        session.add(ConsultationExport(session_id="old-session", phone="0901234567", drive_file_id="old-file"))
        session.commit()
    with pytest.raises(ValueError, match="migration review"):
        drive_oauth.begin(_account(db, "owner-id"), "owner-token")


def test_member_cannot_call_mutating_drive_endpoints(db, monkeypatch):
    monkeypatch.setattr(admin_auth.security_token_store, "resolve", lambda _, token: "member-id" if token == "member-token" else None)
    monkeypatch.setattr(admin_auth.security_token_store, "touch_admin_session", lambda *_: True)
    app = FastAPI()
    app.include_router(drive_router)
    client = TestClient(app)
    headers = {"Authorization": "Bearer member-token"}
    assert client.get("/admin/drive/status", headers=headers).status_code == 200
    assert client.post("/admin/drive/oauth/start", headers=headers).status_code == 403
    assert client.post("/admin/drive/disconnect", headers=headers).status_code == 403


def test_owner_can_start_oauth_with_browser_bound_cookie(db, monkeypatch):
    monkeypatch.setattr(admin_auth.security_token_store, "resolve", lambda _, token: "owner-id" if token == "owner-token" else None)
    monkeypatch.setattr(admin_auth.security_token_store, "touch_admin_session", lambda *_: True)
    monkeypatch.setattr(drive_oauth, "begin", lambda account, token: ("https://accounts.google.com/example", "nonce") if account.id == "owner-id" and token == "owner-token" else None)
    app = FastAPI()
    app.include_router(drive_router)
    response = TestClient(app).post("/admin/drive/oauth/start", headers={"Authorization": "Bearer owner-token"})
    assert response.status_code == 200
    assert response.json()["authorization_url"].startswith("https://accounts.google.com/")
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert "path=/api/v1/admin/drive/oauth/callback" in cookie


@pytest.mark.parametrize("google_email,refresh_token", [
    ("other@gmail.com", "refresh"), ("drive-a@gmail.com", None),
])
def test_oauth_rejects_wrong_email_or_missing_refresh(db, monkeypatch, google_email, refresh_token):
    _oauth_settings(monkeypatch)
    nonce = "browser-secret"
    payload = json.dumps({"account_id": "owner-id", "verifier": "pkce-verifier",
                          "admin_token_digest": hashlib.sha256(b"owner-token").hexdigest(),
                          "nonce_hash": hashlib.sha256(nonce.encode()).hexdigest()})
    monkeypatch.setattr(drive_oauth.security_token_store, "consume", lambda *_: payload)
    monkeypatch.setattr(drive_oauth.security_token_store, "resolve_digest", lambda *_: "owner-id")
    class TokenResponse:
        def raise_for_status(self): pass
        def json(self):
            return {"access_token": "short-lived", "refresh_token": refresh_token,
                    "id_token": "signed-id", "scope": drive_oauth.DRIVE_SCOPE}
    monkeypatch.setattr(drive_oauth.httpx, "post", lambda *args, **kwargs: TokenResponse())
    monkeypatch.setattr(drive_oauth.id_token, "verify_oauth2_token",
                        lambda *args: {"email": google_email, "email_verified": True})
    with pytest.raises(ValueError):
        drive_oauth.finish("state", nonce, "code")
    with db() as session:
        assert session.get(DriveConnection, "primary") is None
