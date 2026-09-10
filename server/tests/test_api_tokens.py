# ruff: noqa: EXE002
"""Tests for API token store and Bearer auth on the web API."""

from __future__ import annotations

import time

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from memory_mcp.web import app as app_mod  # noqa: E402
from memory_mcp.web.api_tokens import (  # noqa: E402
    TokenStore,
    ip_allowed,
    normalize_scopes,
    parse_bearer,
)
from memory_mcp.web import auth as auth_mod  # noqa: E402


@pytest.fixture
def token_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def store(token_dir):
    return TokenStore()


def test_create_and_verify(store) -> None:
    rec, plaintext = store.create(
        name="bot", scopes=["memory:read", "memory:write"]
    )
    assert rec.id.startswith("tok_")
    assert plaintext.startswith("mem_")
    assert rec.token_hash != plaintext
    assert "token" not in rec.to_public_dict()
    ok = store.verify(plaintext, client_ip="1.2.3.4")
    assert ok is not None
    assert ok.id == rec.id
    assert ok.last_used_ip == "1.2.3.4"


def test_parse_bearer() -> None:
    assert parse_bearer("not-a-token") is None
    rec_id, full = parse_bearer("mem_tok_abc123_secretpart")
    assert rec_id == "tok_abc123"
    assert full.startswith("mem_")


def test_revoke_and_expiry(store) -> None:
    rec, pt = store.create(name="x", scopes=["memory:read"])
    store.revoke(rec.id)
    assert store.verify(pt) is None

    rec2, pt2 = store.create(
        name="y", scopes=["memory:read"], expires_at=int(time.time()) - 10
    )
    assert rec2.status == "expired"
    assert store.verify(pt2) is None


def test_ip_allowlist(store) -> None:
    rec, pt = store.create(
        name="ip",
        scopes=["memory:read"],
        allowed_ips=["10.0.0.0/8", "203.0.113.5"],
    )
    assert store.verify(pt, client_ip="10.1.2.3") is not None
    assert store.verify(pt, client_ip="203.0.113.5") is not None
    assert store.verify(pt, client_ip="8.8.8.8") is None


def test_ip_allowed_helper() -> None:
    assert ip_allowed("1.1.1.1", []) is True
    assert ip_allowed("192.168.1.5", ["192.168.0.0/16"]) is True
    assert ip_allowed("10.0.0.1", ["192.168.0.0/16"]) is False


def test_normalize_scopes() -> None:
    assert normalize_scopes(["memory:write", "memory:read"]) == [
        "memory:read",
        "memory:write",
    ]
    with pytest.raises(ValueError):
        normalize_scopes(["nope"])
    with pytest.raises(ValueError):
        normalize_scopes([])


def test_required_scope_map() -> None:
    assert auth_mod.required_scope("GET", "/api/memories") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/memories") == "memory:write"
    assert auth_mod.required_scope("DELETE", "/api/memories/abc") == "memory:delete"
    assert auth_mod.required_scope("GET", "/api/stats") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/config") == "__admin_cookie__"
    assert auth_mod.required_scope("GET", "/api/tokens") == "__admin_cookie__"
    assert auth_mod.required_scope("POST", "/api/test") == "__admin_cookie__"
    assert auth_mod.required_scope("GET", "/api/health") is None


@pytest.fixture
def authed_client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    client = TestClient(app_mod.app)
    r = client.post(
        "/api/login",
        json={"username": "admin", "password": "test-admin-pw"},
    )
    assert r.json()["ok"] is True
    return client


def test_create_token_api_returns_secret_once(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "llm", "preset": "read_write", "expires_in_days": 30},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["token"]["token"].startswith("mem_")
    plaintext = data["token"]["token"]

    listed = authed_client.get("/api/tokens").json()
    assert listed["ok"] is True
    assert len(listed["tokens"]) == 1
    assert "token" not in listed["tokens"][0]
    assert listed["tokens"][0]["token_prefix"]

    # Bearer works for memory read (may fail store backend but auth must pass)
    r2 = authed_client.get(
        "/api/memories",
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    # Config incomplete → ok:false body, but not 401/403
    assert r2.status_code == 200
    assert r2.json().get("ok") is False or r2.json().get("ok") is True


def test_bearer_forbidden_on_config(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "rw", "preset": "full_memory"},
    )
    pt = r.json()["token"]["token"]
    r2 = authed_client.get(
        "/api/config",
        headers={"Authorization": f"Bearer {pt}"},
    )
    assert r2.status_code == 403


def test_bearer_scope_enforced(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "ro", "preset": "read"},
    )
    pt = r.json()["token"]["token"]
    # write should 403
    r2 = authed_client.post(
        "/api/memories",
        headers={"Authorization": f"Bearer {pt}"},
        json={"content": "hello"},
    )
    assert r2.status_code == 403
    assert "memory:write" in r2.json()["error"]


def test_revoke_blocks_bearer(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "tmp", "preset": "read"},
    )
    tid = r.json()["token"]["id"]
    pt = r.json()["token"]["token"]
    authed_client.post(f"/api/tokens/{tid}/revoke")
    r2 = authed_client.get(
        "/api/memories",
        headers={"Authorization": f"Bearer {pt}"},
    )
    assert r2.status_code == 401


def test_rotate_token(store) -> None:
    rec, pt1 = store.create(name="rot", scopes=["memory:read"])
    assert store.verify(pt1) is not None
    rotated = store.rotate(rec.id)
    assert rotated is not None
    rec2, pt2 = rotated
    assert pt2 != pt1
    assert store.verify(pt1) is None
    assert store.verify(pt2) is not None
    assert rec2.token_hash != rec.token_hash


def test_rotate_token_api(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "rotate-me", "preset": "read"},
    )
    tid = r.json()["token"]["id"]
    pt1 = r.json()["token"]["token"]
    r2 = authed_client.post(f"/api/tokens/{tid}/rotate")
    assert r2.status_code == 200
    pt2 = r2.json()["token"]["token"]
    assert pt2 != pt1
    assert authed_client.get(
        "/api/memories",
        headers={"Authorization": f"Bearer {pt1}"},
    ).status_code == 401
    assert authed_client.get(
        "/api/memories",
        headers={"Authorization": f"Bearer {pt2}"},
    ).status_code == 200


def test_pause_and_resume_token(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "pause-me", "preset": "read"},
    )
    tid = r.json()["token"]["id"]
    pt = r.json()["token"]["token"]

    paused = authed_client.post(f"/api/tokens/{tid}/pause")
    assert paused.status_code == 200
    assert paused.json()["token"]["status"] == "revoked"

    blocked = authed_client.get(
        "/api/memories",
        headers={"Authorization": f"Bearer {pt}"},
    )
    assert blocked.status_code == 401

    resumed = authed_client.post(f"/api/tokens/{tid}/resume")
    assert resumed.status_code == 200
    assert resumed.json()["token"]["status"] == "active"

    allowed = authed_client.get(
        "/api/memories",
        headers={"Authorization": f"Bearer {pt}"},
    )
    assert allowed.status_code == 200


def test_unauthenticated_401(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret")
    client = TestClient(app_mod.app)
    r = client.get("/api/memories")
    assert r.status_code == 401
