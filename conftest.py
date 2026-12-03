"""Global pytest safety policy.

Local application settings still come from .env. Only destructive fallbacks
and public network access are redirected for the default unit-test profile.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch

import pytest


# This runs before test modules import app.db.postgres. If local PostgreSQL is
# unavailable, SQLAlchemy must never fall back to the restored runtime DB.
_TEST_ROOT = Path(".test-tmp")
_TEST_ROOT.mkdir(parents=True, exist_ok=True)
_TEST_FALLBACK_DB = _TEST_ROOT / f"sqlite-fallback-{os.getpid()}.db"
if os.environ.get("RENTZY_TEST_LIVE_INFRA") != "1":
    os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_FALLBACK_DB.resolve().as_posix()}"
    os.environ["SQLITE_FALLBACK_PATH"] = str(_TEST_FALLBACK_DB)

# Collection imports application singletons before autouse fixtures run. Block
# Redis at that boundary as well, including loopback and pipeline connections.
_redis_patches = []
if os.environ.get("RENTZY_TEST_LIVE_INFRA") != "1":
    from redis import ConnectionError as RedisConnectionError

    for method in ("connect", "connect_check_health"):
        guard = patch(
            f"redis.connection.AbstractConnection.{method}",
            side_effect=RedisConnectionError("Real Redis is disabled for unit tests"),
        )
        guard.start()
        _redis_patches.append(guard)

_LIVE_MARKERS = {"integration", "docker", "network", "live_llm"}


def _allows_live_resources(request: pytest.FixtureRequest) -> bool:
    return any(request.node.get_closest_marker(name) for name in _LIVE_MARKERS)


def _is_loopback(host: object) -> bool:
    value = str(host or "").strip().lower()
    if value in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def isolated_session_stores(request, monkeypatch):
    """Reset the shared objects, preserving references held by other modules."""
    if os.environ.get("RENTZY_TEST_LIVE_INFRA") == "1" and _allows_live_resources(request):
        return
    sessions = sys.modules.get("app.services.session")
    if sessions:
        store = sessions.session_service
        monkeypatch.setattr(store, "_redis_client", None)
        monkeypatch.setattr(store, "_memory_store", {})
    tokens = sys.modules.get("app.core.token_store")
    if tokens:
        store = tokens.security_token_store
        monkeypatch.setattr(store, "_client", lambda: None)
        monkeypatch.setattr(store, "_memory", {})
        monkeypatch.setattr(store, "_redis", None)
        monkeypatch.setattr(store, "_redis_checked", False)
        monkeypatch.setattr(store, "_redis_retry_after", 0.0)


def pytest_unconfigure(config):
    for guard in reversed(_redis_patches):
        guard.stop()


@pytest.fixture(autouse=True)
def block_external_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Unit tests may use loopback, but cannot silently call public services."""
    if _allows_live_resources(request):
        return

    original_connect = socket.socket.connect

    def guarded_connect(sock: socket.socket, address):
        host = address[0] if isinstance(address, tuple) and address else ""
        if not _is_loopback(host):
            raise RuntimeError(
                "External network is disabled for unit tests; add an explicit network marker"
            )
        return original_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


def pytest_sessionfinish(session, exitstatus):
    """Release the process-local SQLite engine before removing its test file."""
    # An infrastructure-only/fully skipped run may never import this module.
    # Importing it during teardown would initialize an unrelated runtime DB.
    postgres = sys.modules.get("app.db.postgres")
    if postgres is not None:
        try:
            postgres.engine.dispose()
        except Exception:
            pass
    for candidate in (
        _TEST_FALLBACK_DB,
        Path(str(_TEST_FALLBACK_DB) + "-wal"),
        Path(str(_TEST_FALLBACK_DB) + "-shm"),
        Path(str(_TEST_FALLBACK_DB) + "-journal"),
    ):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass
