"""Explicit integration tests using only a disposable local Redis 7 container.

Run this file with RENTZY_TEST_LIVE_INFRA=1 and -m integration. Tests never
pull images, use application Redis credentials, or issue FLUSHDB.
"""

import os
import shutil
import subprocess
import time
import uuid

import pytest


pytestmark = [pytest.mark.integration, pytest.mark.docker]


def _service(port):
    from redis import Redis
    from app.services.session import SessionService
    service = SessionService.__new__(SessionService)
    service._redis_client = Redis(host="127.0.0.1", port=port, decode_responses=True, socket_timeout=1, socket_connect_timeout=1)
    service._memory_store = {}
    return service


@pytest.fixture
def disposable_redis(monkeypatch):
    if os.environ.get("RENTZY_TEST_LIVE_INFRA") != "1":
        pytest.skip("Explicit RENTZY_TEST_LIVE_INFRA=1 is required")
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required for disposable Redis integration tests")
    checks = ([docker, "info", "--format", "{{.ServerVersion}}"], [docker, "image", "inspect", "redis:7-alpine"])
    for args in checks:
        result = subprocess.run(args, capture_output=True, timeout=15)
        if result.returncode:
            pytest.skip("Docker daemon and a local redis:7-alpine image are required; tests do not pull images")
    name = f"rentzy-test-{uuid.uuid4().hex}"
    subprocess.run([docker, "run", "--rm", "--detach", "--name", name,
                    "--publish", "127.0.0.1::6379", "redis:7-alpine", "redis-server", "--appendonly", "no"],
                   capture_output=True, text=True, timeout=15, check=True)
    service = None
    try:
        address = subprocess.run([docker, "port", name, "6379/tcp"], capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        port = int(address.rsplit(":", 1)[1])
        for key, value in {"REDIS_HOST": "127.0.0.1", "REDIS_PORT": str(port), "REDIS_PASSWORD": "", "REDIS_DB": "0"}.items():
            monkeypatch.setenv(key, value)
        service = _service(port)
        deadline = time.monotonic() + 5
        while True:
            try:
                service._redis_client.ping()
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        yield port, service
    finally:
        if service:
            service._redis_client.close()
        subprocess.run([docker, "rm", "--force", name], capture_output=True, timeout=10, check=True)


def test_same_session_can_be_written_while_another_request_is_processing(disposable_redis):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    port, service = disposable_redis
    processing, finish = Event(), Event()
    def first_request():
        other = _service(port)
        try:
            other.add_message("same", "user", "first")
            processing.set()
            assert finish.wait(5)
            other.add_message("same", "assistant", "answer")
        finally:
            other._redis_client.close()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(first_request)
        try:
            assert processing.wait(5)
            service.add_message("same", "user", "second")
        finally:
            finish.set()
        first.result(timeout=5)
    assert [m.content for m in service.get_session("same").messages] == ["first", "second", "answer"]
    assert not service._redis_client.keys("rentzy:session:*:lock")


def test_phone_index_reset_and_legacy_snapshot_remain_compatible(disposable_redis):
    _, service = disposable_redis
    client = service._redis_client
    client.hset("rentzy:session:contact", mapping={"messages": "[]", "storage_revision": "5", "storage_generation": "old"})
    client.set("rentzy:session:contact:lock", "leftover-from-old-version", px=60000)
    service.set_user_profile("contact", {"phone": "0901234567"})
    service.update_verified_phone("contact", "0912345678")
    assert client.get("rentzy:phone_index:0901234567") is None
    assert service.get_session_by_phone("0912345678").session_id == "contact"
    assert client.ttl("rentzy:session:contact") > 0
    service.clear_session("contact")
    assert not client.exists("rentzy:session:contact")
    assert not client.exists("rentzy:phone_index:0912345678")
    assert client.get("rentzy:session:contact:lock") == "leftover-from-old-version"


def test_chat_longer_than_old_renewal_interval_returns_200(disposable_redis, monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v1 import chat
    from app.core.config import settings
    from app.core.session_errors import SessionError, session_error_response
    _, service = disposable_redis
    monkeypatch.setattr(settings, "SESSION_AUTH_ENFORCED", False)
    monkeypatch.setattr(chat, "session_service", service)
    monkeypatch.setattr(chat, "_capture_offered_contact", lambda *a: False)
    monkeypatch.setattr(chat.customer_identity_service, "process_message", lambda *a, **k: SimpleNamespace(
        handled=False, resume_request=None, message_saved=False, identity_updated=False))
    monkeypatch.setattr(chat, "enqueue_update", lambda *a, **k: None)
    def generate(*args, **kwargs):
        time.sleep(16)
        return {"intent": "overview", "reply_message": "Membership details", "handled_by": "overview_agent"}
    monkeypatch.setattr(chat, "run_turn_tasks", generate)
    app = FastAPI()
    app.add_exception_handler(SessionError, session_error_response)
    app.include_router(chat.router, prefix="/api/v1")
    response = TestClient(app).post("/api/v1/chat", json={"session_id": "long", "message": "Membership details?"})
    assert response.status_code == 200, response.text
    assert response.json()["reply_message"] == "Membership details"
    assert [m.role for m in service.get_session("long").messages] == ["user", "assistant"]
    assert not service._redis_client.keys("rentzy:session:*:lock")
