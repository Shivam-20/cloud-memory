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
    assert r.json()["ok"] is False
    assert r.status_code == 401


def test_resolved_user_access_uses_current_permissions_and_workspace_grants(monkeypatch) -> None:
    from memory_mcp.web.users import User

    class FakeUsers:
        def get(self, username: str):
            assert username == "limited"
            return User(
                username="limited", role="editor", created_at=1, disabled=0,
                permissions=["workspace:manage"], workspace_access="selected",
                allowed_workspaces=["alpha"],
            )

    monkeypatch.setattr(auth_mod, "UserStore", FakeUsers)
    fields = auth_mod._user_access_fields("limited", "editor")
    assert fields == {
        "permissions": ["workspace:manage"],
        "workspace_access": "selected",
        "allowed_workspaces": ["alpha"],
    }
    assert auth_mod._user_access_fields("any-admin", "admin")["workspace_access"] == "all"


def test_login_rate_limit_helper() -> None:
    auth_mod.reset_login_limiter_for_tests()
    ip = "203.0.113.9"
    for _ in range(auth_mod.LOGIN_MAX_FAILURES):
        auth_mod.record_login_failure(ip)
    assert auth_mod.login_rate_limited(ip) is True


def test_auth_throttle_fails_closed_when_mongo_operation_fails(monkeypatch) -> None:
    from memory_mcp.mongo_db import StoreUnavailable

    class BrokenCollection:
        def find_one(self, *_args, **_kwargs):
            raise RuntimeError("db unavailable")

    monkeypatch.setattr(auth_mod, "_shared_throttle_collection", lambda: BrokenCollection())
    with pytest.raises(StoreUnavailable):
        auth_mod.login_rate_limited("203.0.113.12")


def test_signup_throttle_survives_local_state_reset() -> None:
    ip = "203.0.113.13"
    for _ in range(auth_mod.SIGNUP_MAX_PER_WINDOW):
        auth_mod.record_signup_attempt(ip)
    auth_mod.reset_signup_limiter_for_tests()
    assert auth_mod.signup_rate_limited(ip) is True


def test_auth_throttle_fails_closed_if_ttl_index_setup_fails(monkeypatch) -> None:
    from memory_mcp import mongo_db

    monkeypatch.setattr(
        mongo_db, "ensure_once",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("createIndex denied")),
    )
    with pytest.raises(mongo_db.StoreUnavailable):
        auth_mod.login_rate_limited("203.0.113.14")


def test_auth_throttle_state_has_ttl_index() -> None:
    auth_mod.record_login_failure("203.0.113.11")
    from memory_mcp.mongo_db import get_db

    indexes = get_db()["auth_throttles"].index_information()
    assert any(index.get("expireAfterSeconds") == 0 for index in indexes.values())


def test_login_throttle_survives_local_state_reset() -> None:
    ip = "203.0.113.10"
    for _ in range(auth_mod.LOGIN_MAX_FAILURES):
        auth_mod.record_login_failure(ip)
    auth_mod.reset_login_limiter_for_tests()
    assert auth_mod.login_rate_limited(ip) is True
    auth_mod.clear_login_failures(ip)
    assert auth_mod.login_rate_limited(ip) is False
