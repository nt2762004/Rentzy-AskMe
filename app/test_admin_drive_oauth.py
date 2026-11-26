"""Offline security regression tests for first-Gmail-wins Drive OAuth."""

from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import auth as auth_api
from app.api.v1.admin_drive import router as drive_router
from app.core import auth as admin_auth
from app.core.token_store import SecurityTokenStore
from app.models.consultation_export import ConsultationExport
from app.models.document import Base
from app.models.drive_connection import DriveConnection
from app.services import drive_oauth


@pytest.fixture
def setup(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    store = SecurityTokenStore()
    monkeypatch.setattr(store, "_client", lambda: None)
    monkeypatch.setattr(admin_auth, "security_token_store", store)
    monkeypatch.setattr(drive_oauth, "security_token_store", store)
    monkeypatch.setattr(drive_oauth, "SessionLocal", factory)
    monkeypatch.setattr(drive_oauth, "engine", engine)
    monkeypatch.setattr(auth_api.settings, "ADMIN_PASSWORD", "shared access password 123")
    settings = drive_oauth.settings
    for key, value in {
        "GOOGLE_OAUTH_CLIENT_ID": "client-id",
        "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
        "GOOGLE_OAUTH_REDIRECT_URI": "https://rentzy.example/api/v1/admin/drive/oauth/callback",
        "GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }.items():
        monkeypatch.setattr(settings, key, value)
    app = FastAPI()
    app.include_router(auth_api.router)
    app.include_router(drive_router)
    client = TestClient(app)
    token = client.post("/auth/admin-login", json={"password": "shared access password 123"}).json()["token"]
    return client, factory, store, token


def _header(token):
    return {"Authorization": f"Bearer {token}"}


def _google_response(monkeypatch, email="anyone@gmail.com", refresh="secret-refresh", verified=True):
    class TokenResponse:
        def raise_for_status(self): pass
        def json(self):
            return {"access_token": "short-lived", "refresh_token": refresh,
                    "id_token": "signed-id", "scope": drive_oauth.DRIVE_SCOPE}
    monkeypatch.setattr(drive_oauth.httpx, "post", lambda *args, **kwargs: TokenResponse())
    monkeypatch.setattr(drive_oauth.id_token, "verify_oauth2_token",
                        lambda *args, **kwargs: {"email": email, "email_verified": verified})
    monkeypatch.setattr(drive_oauth, "_build_drive", lambda *args, **kwargs: object())
    monkeypatch.setattr(drive_oauth, "_ensure_folder", lambda _: "folder-one")


def test_first_verified_gmail_is_bound_and_later_admin_is_read_only(setup, monkeypatch):
    client, db, _, token = setup
    _google_response(monkeypatch)
    assert client.get("/admin/drive/status").status_code == 401
    assert client.post("/admin/drive/disconnect", headers=_header(token)).status_code == 404
    first = client.post("/admin/drive/oauth/start", headers=_header(token))
    assert first.status_code == 200
    url = first.json()["authorization_url"]
    params = parse_qs(urlparse(url).query)
    assert params["code_challenge_method"] == ["S256"]
    assert drive_oauth.DRIVE_SCOPE in params["scope"][0]
    assert "httponly" in first.headers["set-cookie"].lower()
    state = params["state"][0]
    nonce = client.cookies.get("rentzy_drive_oauth_browser")
    with pytest.raises(ValueError, match="browser session mismatch"):
        drive_oauth.finish(state, "wrong-browser", "code")
    second = client.post("/admin/drive/oauth/start", headers=_header(token))
    state = parse_qs(urlparse(second.json()["authorization_url"]).query)["state"][0]
    nonce = client.cookies.get("rentzy_drive_oauth_browser")
    assert drive_oauth.finish(state, nonce, "code") == "anyone@gmail.com"
    with db() as session:
        row = session.get(DriveConnection, "primary")
        assert row.google_email == "anyone@gmail.com"
        assert row.encrypted_refresh_token != "secret-refresh"
        assert Fernet(drive_oauth.settings.GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY.encode()).decrypt(
            row.encrypted_refresh_token.encode()) == b"secret-refresh"
    assert client.post("/admin/drive/oauth/start", headers=_header(token)).status_code == 409
    assert client.post("/auth/admin-logout", headers=_header(token)).status_code == 200
    later_token = client.post("/auth/admin-login", json={"password": "shared access password 123"}).json()["token"]
    status = client.get("/admin/drive/status", headers=_header(later_token)).json()
    assert status["google_email"] == "anyone@gmail.com"
    assert status["can_connect"] is False
    assert client.post("/admin/drive/oauth/start", headers=_header(later_token)).status_code == 409


def test_oauth_uses_initiating_admin_session_not_an_exclusive_slot(setup, monkeypatch):
    client, db, _, first_token = setup
    _google_response(monkeypatch)
    start = client.post("/admin/drive/oauth/start", headers=_header(first_token))
    state = parse_qs(urlparse(start.json()["authorization_url"]).query)["state"][0]
    nonce = client.cookies.get("rentzy_drive_oauth_browser")

    second_token = client.post("/auth/admin-login", json={"password": "shared access password 123"}).json()["token"]
    assert client.post("/auth/admin-logout", headers=_header(second_token)).status_code == 200
    assert drive_oauth.finish(state, nonce, "code") == "anyone@gmail.com"
    with db() as session:
        assert session.get(DriveConnection, "primary").google_email == "anyone@gmail.com"


def test_oauth_verifies_google_identity_with_small_clock_skew(setup, monkeypatch):
    client, db, _, token = setup
    _google_response(monkeypatch)
    observed = {}

    def verify(token_value, request, audience, *, clock_skew_in_seconds):
        observed.update(token=token_value, audience=audience, skew=clock_skew_in_seconds)
        return {"email": "anyone@gmail.com", "email_verified": True}

    monkeypatch.setattr(drive_oauth.id_token, "verify_oauth2_token", verify)
    start = client.post("/admin/drive/oauth/start", headers=_header(token))
    state = parse_qs(urlparse(start.json()["authorization_url"]).query)["state"][0]
    nonce = client.cookies.get("rentzy_drive_oauth_browser")

    assert drive_oauth.finish(state, nonce, "code") == "anyone@gmail.com"
    assert observed == {
        "token": "signed-id",
        "audience": "client-id",
        "skew": drive_oauth.ID_TOKEN_CLOCK_SKEW_SECONDS,
    }
    with db() as session:
        assert session.get(DriveConnection, "primary") is not None


def test_oauth_rejects_logged_out_initiating_admin(setup):
    client, db, _, token = setup
    start = client.post("/admin/drive/oauth/start", headers=_header(token))
    state = parse_qs(urlparse(start.json()["authorization_url"]).query)["state"][0]
    nonce = client.cookies.get("rentzy_drive_oauth_browser")
    assert client.post("/auth/admin-logout", headers=_header(token)).status_code == 200
    with pytest.raises(ValueError, match="Admin session expired"):
        drive_oauth.finish(state, nonce, "code")
    with db() as session:
        assert session.get(DriveConnection, "primary") is None


@pytest.mark.parametrize("email,refresh,verified", [
    ("anyone@gmail.com", None, True), ("anyone@gmail.com", "refresh", False),
    ("", "refresh", True),
])
def test_oauth_rejects_missing_identity_or_refresh(setup, monkeypatch, email, refresh, verified):
    client, db, _, token = setup
    _google_response(monkeypatch, email, refresh, verified)
    url = client.post("/admin/drive/oauth/start", headers=_header(token)).json()["authorization_url"]
    state = parse_qs(urlparse(url).query)["state"][0]
    nonce = client.cookies.get("rentzy_drive_oauth_browser")
    with pytest.raises(ValueError):
        drive_oauth.finish(state, nonce, "code")
    with db() as session:
        assert session.get(DriveConnection, "primary") is None


def test_preexisting_drive_file_ids_block_first_bind(setup):
    _, db, _, token = setup
    with db() as session:
        session.add(ConsultationExport(session_id="old-session", phone="0901234567", drive_file_id="old-file"))
        session.commit()
    with pytest.raises(ValueError, match="Existing Drive file IDs"):
        drive_oauth.begin(token)
