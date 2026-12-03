"""Regression tests for independent shared-password Admin sessions."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import auth as auth_api
from app.core import auth as admin_auth
from app.core.token_store import SecurityTokenStore


@pytest.fixture
def admin_client(monkeypatch):
    store = SecurityTokenStore()
    monkeypatch.setattr(store, "_client", lambda: None)
    monkeypatch.setattr(admin_auth, "security_token_store", store)
    monkeypatch.setattr(auth_api.settings, "ADMIN_PASSWORD", "shared access password 123")
    app = FastAPI()
    app.include_router(auth_api.router)
    return TestClient(app), store


def _login(client, password="shared access password 123"):
    return client.post("/auth/admin-login", json={"password": password})


def test_password_is_the_only_login_step(admin_client):
    client, _ = admin_client
    assert _login(client, "wrong").status_code == 401
    response = _login(client)
    assert response.status_code == 200
    assert set(response.json()) == {"success", "token"}
    token = response.json()["token"]
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {token}"}).json() == {"valid": True}
    assert client.post("/auth/admin-gate", json={"password": "x"}).status_code == 404
    assert client.post("/auth/admin-setup", json={"email": "x", "password": "x"}).status_code == 404


def test_incorrect_unicode_password_is_rejected(admin_client):
    client, _ = admin_client
    assert _login(client, "mật khẩu sai 🔒").status_code == 401


def test_unicode_admin_password_can_log_in(admin_client, monkeypatch):
    client, _ = admin_client
    password = "mật khẩu quản trị 🔒 123"
    monkeypatch.setattr(auth_api.settings, "ADMIN_PASSWORD", password)
    assert _login(client, "wrong").status_code == 401
    assert _login(client, password + "x").status_code == 401
    response = _login(client, password)
    assert response.status_code == 200
    token = response.json()["token"]
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {token}"}).json() == {"valid": True}


def test_multiple_admin_sessions_logout_and_idle_expiry_are_independent(admin_client):
    client, store = admin_client
    first_token = _login(client).json()["token"]
    second_token = _login(client).json()["token"]
    assert first_token != second_token
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {first_token}"}).json() == {"valid": True}
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {second_token}"}).json() == {"valid": True}

    assert client.post("/auth/admin-logout", headers={"Authorization": f"Bearer {first_token}"}).status_code == 200
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {first_token}"}).json() == {"valid": False}
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {second_token}"}).json() == {"valid": True}

    store._memory[store._admin_idle_key(store._digest(second_token))] = ("1", 0)
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {second_token}"}).json() == {"valid": False}
    replacement_token = _login(client).json()["token"]
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {replacement_token}"}).json() == {"valid": True}
