"""Rate limiter enforcement and idle-key eviction."""

from __future__ import annotations

import time
import types
from collections import deque

import pytest

from memory_mcp import rate_limit


class _Req:
    def __init__(self, path: str = "/api/memories", ip: str = "10.0.0.1"):
        self.url = types.SimpleNamespace(path=path)
        self.state = types.SimpleNamespace(auth=None)
        self.client = types.SimpleNamespace(host=ip)
        self.headers: dict = {}


@pytest.fixture(autouse=True)
def _reset_limiter():
    rate_limit.reset_for_tests()
    yield
    rate_limit.reset_for_tests()


def test_limit_is_enforced(monkeypatch):
    monkeypatch.setenv("MEMORY_RATE_LIMIT_PER_MIN", "2")
    req = _Req()
    assert rate_limit.check(req) is None
    assert rate_limit.check(req) is None
    limited = rate_limit.check(req)
    assert limited is not None
    retry, limit = limited
    assert limit == 2 and retry >= 1


def test_readiness_and_health_are_skipped(monkeypatch):
    monkeypatch.setenv("MEMORY_RATE_LIMIT_PER_MIN", "1")
    for path in ("/api/health", "/api/ready", "/metrics"):
        req = _Req(path=path)
        assert rate_limit.check(req) is None
        assert rate_limit.check(req) is None


def test_idle_identity_is_evicted(monkeypatch):
    monkeypatch.setenv("MEMORY_RATE_LIMIT_PER_MIN", "5")
    rate_limit._hits["ip:stale"] = deque([time.time() - 120])
    rate_limit._last_sweep = 0.0
    assert rate_limit.check(_Req(ip="10.0.0.2")) is None
    assert "ip:stale" not in rate_limit._hits
    assert "ip:10.0.0.2" in rate_limit._hits
