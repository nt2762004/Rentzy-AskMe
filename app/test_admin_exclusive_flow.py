"""Regression tests for the two-step, single-operator Admin flow."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import auth as auth_api
from app.core import auth as admin_auth
from app.core.token_store import SecurityTokenStore
from app.models.document import Base
from app.services import admin_accounts


@pytest.fixture
def admin_client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    store = SecurityTokenStore()
    monkeypatch.setattr(store, "_client", lambda: None)
    monkeypatch.setattr(auth_api, "SessionLocal", sessions)
    monkeypatch.setattr(auth_api, "engine", engine)
    monkeypatch.setattr(admin_auth, "SessionLocal", sessions)
    monkeypatch.setattr(admin_auth, "engine", engine)
    monkeypatch.setattr(admin_accounts, "SessionLocal", sessions)
    monkeypatch.setattr(admin_accounts, "engine", engine)
    monkeypatch.setattr(auth_api, "security_token_store", store)
    monkeypatch.setattr(admin_auth, "security_token_store", store)
    monkeypatch.setattr(auth_api.settings, "ADMIN_PASSWORD", "shared access password 123")
    app = FastAPI()
    app.include_router(auth_api.router)
    return TestClient(app), store


def _gate(client):
    response = client.post("/auth/admin-gate", json={"password": "shared access password 123"})
    assert response.status_code == 200
    return {"X-Admin-Gate": response.json()["gate_token"]}


def test_first_account_requires_gate_and_becomes_owner(admin_client):
    client, _ = admin_client
    assert client.get("/auth/admin-setup-status").status_code == 401
    assert client.post("/auth/admin-gate", json={"password": "wrong"}).status_code == 401
    gate = _gate(client)
    assert client.get("/auth/admin-setup-status", headers=gate).json() == {"needs_setup": True}
    payload = {"email": "first@example.com", "password": "personal password 123"}
    assert client.post("/auth/admin-setup", json=payload).status_code == 401
    assert client.post("/auth/admin-setup", headers=gate, json={"email": "first@example.com", "password": "shared access password 123"}).status_code == 422
    response = client.post("/auth/admin-setup", json=payload, headers=gate)
    assert response.status_code == 201
    assert response.json()["account"]["role"] == "owner"
    assert client.get("/auth/admin-setup-status", headers=gate).status_code == 401
    second_gate = _gate(client)
    assert client.get("/auth/admin-setup-status", headers=second_gate).json() == {"needs_setup": False}
    assert client.post("/auth/admin-setup", json={"email": "other@example.com", "password": "another password 123"}, headers=second_gate).status_code == 409


def test_one_admin_at_a_time_logout_and_idle_expiry(admin_client):
    client, store = admin_client
    owner = client.post("/auth/admin-setup", headers=_gate(client),
                        json={"email": "owner@example.com", "password": "personal password 123"}).json()
    owner_token = owner["token"]
    created = client.post("/auth/admin-accounts", headers={"Authorization": f"Bearer {owner_token}"},
                          json={"email": "member@example.com", "password": "member password 123"})
    assert created.status_code == 201
    member_gate = _gate(client)
    payload = {"email": "member@example.com", "password": "member password 123"}
    assert client.post("/auth/admin-login", headers=member_gate, json=payload).status_code == 423
    assert client.post("/auth/admin-logout", headers={"Authorization": f"Bearer {owner_token}"}).status_code == 200
    member = client.post("/auth/admin-login", headers=member_gate, json=payload)
    assert member.status_code == 200
    member_token = member.json()["token"]
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {owner_token}"}).json()["valid"] is False
    assert client.post("/auth/admin-login", headers=_gate(client),
                       json={"email": "owner@example.com", "password": "personal password 123"}).status_code == 423
    # Simulate inactivity: a stale holder cannot regain access by presenting its old token.
    store._memory[store._ADMIN_ACTIVE_KEY] = (store._digest(member_token), 0)
    assert client.get("/auth/admin-verify", headers={"Authorization": f"Bearer {member_token}"}).json()["valid"] is False
    assert client.post("/auth/admin-login", headers=_gate(client),
                       json={"email": "owner@example.com", "password": "personal password 123"}).status_code == 200
