"""The default test profile cannot contact application Redis, even on loopback."""

import os
import socket

import pytest
from redis import Redis
from redis.exceptions import ConnectionError


def test_unit_profile_blocks_redis_before_socket_connect(monkeypatch):
    if os.environ.get("RENTZY_TEST_LIVE_INFRA") == "1":
        pytest.skip("Offline profile only")
    def unexpected_connect(*args):
        pytest.fail("Redis reached a real socket")
    monkeypatch.setattr(socket.socket, "connect", unexpected_connect)
    with pytest.raises(ConnectionError, match="Real Redis is disabled"):
        Redis(host="127.0.0.1", port=6379).ping()
