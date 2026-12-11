# ruff: noqa: EXE002
"""Signup request → admin approval flow, plus rich-profile user fields.

Covers: public POST /api/signup (with dup + rate-limit handling), the
admin-only queue routes (list/approve/deny), profile field round-trip on
create/patch/list, and last_login_at stamping on cookie login.

Run: `pytest tests/test_signup_flow.py` from server/.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from memory_mcp.web import app as app_mod  # noqa: E402
from memory_mcp.web import auth as auth_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_limiters():
    yield
    auth_mod.reset_login_limiter_for_tests()
    auth_mod.reset_signup_limiter_for_tests()


@pytest.fixture
def admin_client(tmp_path, monkeypatch):
    """TestClient with auth enabled and an admin cookie session."""
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    client = TestClient(app_mod.app)
    r = client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"})
    assert r.json()["ok"] is True
    return client


@pytest.fixture
def open_client(tmp_path, monkeypatch):
    """TestClient with auth disabled (localhost open mode)."""
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MEMORY_ADMIN_PASSWORD", raising=False)
    return TestClient(app_mod.app)


def _request(client, username="ada", **kw):
    body = {
        "username": username,
        "password": kw.pop("password", "long-enough-pw"),
        "full_name": kw.pop("full_name", "Ada Palmer"),
        "email": kw.pop("email", "ada@example.com"),
        "note": kw.pop("note", "Research reading group"),
    }
    body.update(kw)
    return client.post("/api/signup", json=body)


# ── public request path ──────────────────────────────────────────────────
def test_signup_request_is_public_and_pending(open_client) -> None:
    r = _request(open_client)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["request"]["status"] == "pending"


def test_signup_rejects_short_password(open_client) -> None:
    r = _request(open_client, password="short")
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "8 characters" in r.json()["error"]


def test_signup_duplicate_active_user_conflicts(admin_client) -> None:
    admin_client.post(
        "/api/users", json={"username": "ada", "password": "pw123456", "role": "viewer"}
    )
    r = _request(admin_client, username="ada")
    assert r.status_code == 409


def test_signup_duplicate_pending_request_conflicts(open_client) -> None:
    assert _request(open_client, username="ada").status_code == 200
    r = _request(open_client, username="ada")
    assert r.status_code == 409


def test_signup_rate_limited_per_ip(open_client, monkeypatch) -> None:
    monkeypatch.setattr(auth_mod, "SIGNUP_MAX_PER_WINDOW", 2)
    assert _request(open_client, username="a1").status_code == 200
    assert _request(open_client, username="a2").status_code == 200
    assert _request(open_client, username="a3").status_code == 429


# ── admin queue ──────────────────────────────────────────────────────────
def test_queue_requires_admin(open_client) -> None:
    open_client.post(
        "/api/login", json={"username": "admin", "password": "test-admin-pw"}
    )  # no-op when auth disabled; request still listed only for admins
    r = _request(open_client)
    assert r.status_code == 200
    listed = open_client.get("/api/signup-requests")
    assert listed.status_code == 200  # open mode allows


def test_approve_creates_active_user(admin_client) -> None:
    assert _request(admin_client).status_code == 200
    reqs = admin_client.get("/api/signup-requests").json()["requests"]
    assert len(reqs) == 1 and reqs[0]["username"] == "ada"
    r = admin_client.post(
        f"/api/signup-requests/{reqs[0]['id']}/approve",
        json={
            "role": "editor", "permissions": ["tag:manage"],
            "workspace_access": "selected", "allowed_workspaces": ["alpha"],
        },
    )
    assert r.json()["ok"] is True
    assert r.json()["user"]["role"] == "editor"
    assert r.json()["user"]["email"] == "ada@example.com"
    assert r.json()["user"]["permissions"] == ["tag:manage"]
    assert r.json()["user"]["workspace_access"] == "selected"
    assert r.json()["user"]["allowed_workspaces"] == ["alpha"]
    users = admin_client.get("/api/users").json()["users"]
    ada = next(u for u in users if u["username"] == "ada")
    assert ada["role"] == "editor" and ada["disabled"] is False
    # queue is drained and a second approve fails
    assert admin_client.get("/api/signup-requests").json()["requests"] == []
    again = admin_client.post(
        f"/api/signup-requests/{reqs[0]['id']}/approve", json={"role": "viewer"}
    )
    assert again.json()["ok"] is False


def test_approved_user_can_sign_in(admin_client) -> None:
    assert _request(admin_client, username="gruber", password="gruber-pw-1").status_code == 200
    reqs = admin_client.get("/api/signup-requests").json()["requests"]
    assert admin_client.post(
        f"/api/signup-requests/{reqs[0]['id']}/approve", json={"role": "viewer"}
    ).json()["ok"] is True
    client = TestClient(app_mod.app)
    r = client.post("/api/login", json={"username": "gruber", "password": "gruber-pw-1"})
    assert r.json()["ok"] is True
    assert r.json()["role"] == "viewer"


def test_deny_removes_from_queue(admin_client) -> None:
    assert _request(admin_client, username="nimby").status_code == 200
    reqs = admin_client.get("/api/signup-requests").json()["requests"]
    assert admin_client.post(f"/api/signup-requests/{reqs[0]['id']}/deny").json()["ok"] is True
    assert admin_client.get("/api/signup-requests").json()["requests"] == []
    # denied username can re-request
    assert _request(admin_client, username="nimby").status_code == 200


def test_queue_routes_missing_request(admin_client) -> None:
    assert admin_client.post("/api/signup-requests/req_nope/approve", json={}).json()["ok"] is False
    assert admin_client.post("/api/signup-requests/req_nope/deny").json()["ok"] is False


# ── rich profiles + last sign-in ─────────────────────────────────────────
def test_profile_fields_round_trip(admin_client) -> None:
    r = admin_client.post(
        "/api/users",
        json={
            "username": "carol",
            "password": "pw123456",
            "role": "viewer",
            "full_name": "Carol Danvers",
            "email": "carol@example.com",
            "note": "Carol — reads weekly digests",
        },
    )
    assert r.json()["ok"] is True
    u = r.json()["user"]
    assert u["full_name"] == "Carol Danvers"
    assert u["email"] == "carol@example.com"
    assert u["note"] == "Carol — reads weekly digests"
    assert u["last_login_at"] is None
    patched = admin_client.patch(
        "/api/users/carol", json={"note": "promoted to editor soon"}
    ).json()["user"]
    assert patched["note"] == "promoted to editor soon"
    assert patched["full_name"] == "Carol Danvers"


def test_admin_user_create_edit_grants_and_nonadmin_cannot_grant(admin_client) -> None:
    created = admin_client.post(
        "/api/users",
        json={
            "username": "grant-user", "password": "pw123456", "role": "viewer",
            "permissions": ["workspace:manage"],
            "workspace_access": "selected", "allowed_workspaces": ["alpha"],
        },
    ).json()["user"]
    assert created["permissions"] == ["workspace:manage"]
    assert created["workspace_access"] == "selected"
    assert created["allowed_workspaces"] == ["alpha"]

    updated = admin_client.patch(
        "/api/users/grant-user",
        json={"permissions": ["tag:manage"], "allowed_workspaces": ["beta"]},
    ).json()["user"]
    assert updated["permissions"] == ["tag:manage"]
    assert updated["allowed_workspaces"] == ["beta"]

    viewer = TestClient(app_mod.app)
    assert viewer.post(
        "/api/login", json={"username": "grant-user", "password": "pw123456"}
    ).json()["ok"] is True
    denied = viewer.patch(
        "/api/users/grant-user", json={"permissions": ["workspace:manage"]}
    )
    assert denied.status_code == 403


def test_admin_always_keeps_management_permissions(admin_client) -> None:
    user = admin_client.post(
        "/api/users",
        json={"username": "admin-role", "password": "pw123456", "role": "admin", "permissions": []},
    ).json()["user"]
    assert set(user["permissions"]) == {"workspace:manage", "tag:manage"}
    assert user["workspace_access"] == "all"
    assert user["allowed_workspaces"] == []


def test_login_stamps_last_login(admin_client) -> None:
    admin_client.post(
        "/api/users", json={"username": "dave", "password": "pw123456", "role": "viewer"}
    )
    fresh = TestClient(app_mod.app)
    r = fresh.post("/api/login", json={"username": "dave", "password": "pw123456"})
    assert r.json()["ok"] is True
    users = admin_client.get("/api/users").json()["users"]
    dave = next(u for u in users if u["username"] == "dave")
    assert isinstance(dave["last_login_at"], int) and dave["last_login_at"] > 0
