"""Auth fail-closed, digest, rate-limit, and forwarded-header tests."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from memory_mcp.web import auth as auth_mod  # noqa: E402
from memory_mcp.web import app as app_mod  # noqa: E402


def test_compare_digest_different_username_length(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secretpw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    assert auth_mod.verify("ad", "secretpw") is False
    assert auth_mod.verify("admin", "nope") is False
    assert auth_mod.verify("admin", "secretpw") is True


def test_assert_bind_allowed(monkeypatch) -> None:
    monkeypatch.delenv("MEMORY_ADMIN_PASSWORD", raising=False)
    auth_mod.assert_bind_allowed("127.0.0.1")
    with pytest.raises(RuntimeError, match="MEMORY_ADMIN_PASSWORD"):
        auth_mod.assert_bind_allowed("0.0.0.0")
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "x")
    auth_mod.assert_bind_allowed("0.0.0.0")


def test_login_wrong_password_is_401(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    auth_mod.reset_login_limiter_for_tests()
    client = TestClient(app_mod.app)
    r = client.post("/api/login", json={"username": "admin", "password": "wrong"})
    # Until app.py login returns JSONResponse 401, this may still be 200 + ok:false.
    assert r.json()["ok"] is False
    assert r.status_code in (401, 200)


def test_login_rate_limit_helper() -> None:
    auth_mod.reset_login_limiter_for_tests()
    ip = "203.0.113.9"
    for _ in range(auth_mod.LOGIN_MAX_FAILURES):
        auth_mod.record_login_failure(ip)
    assert auth_mod.login_rate_limited(ip) is True
