# ruff: noqa: EXE002
"""Tests for API token store and Bearer auth on the web API."""

from __future__ import annotations

import json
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


def test_list_filters_for_user(store) -> None:
    a, _ = store.create(name="a", scopes=["memory:read"], for_user="alice")
    b, _ = store.create(name="b", scopes=["memory:read"], for_user="bob")
    legacy, _ = store.create(name="legacy", scopes=["memory:read"])
    assert len(store.list(for_user="alice")) == 1
    assert store.list(for_user="alice")[0].id == a.id
    assert len(store.list(for_user="__unassigned__")) == 1
    assert store.list(for_user="__unassigned__")[0].id == legacy.id
    assert len(store.list()) == 3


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


def test_management_scopes_require_read_without_implying_write(store) -> None:
    for management_scope in ("workspace:manage", "tag:manage"):
        scopes = normalize_scopes(["memory:read", management_scope])
        assert scopes == ["memory:read", management_scope]
        assert "memory:write" not in scopes
        with pytest.raises(ValueError, match="require memory:read"):
            normalize_scopes([management_scope])

    rec, _ = store.create(name="legacy-read", scopes=["memory:read"])
    assert store.get(rec.id).scopes == ["memory:read"]


def test_required_scope_map() -> None:
    assert auth_mod.required_scope("GET", "/api/memories") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/memories") == "memory:write"
    assert auth_mod.required_scope("DELETE", "/api/memories/abc") == "memory:delete"
    assert auth_mod.required_scope("GET", "/api/stats") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/config") == "__admin_cookie__"
    assert auth_mod.required_scope("GET", "/api/tokens") == "__admin_cookie__"
    assert auth_mod.required_scope("POST", "/api/test") == "__admin_cookie__"
    assert auth_mod.required_scope("GET", "/api/schema") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/health") is None
    # Remote MCP must accept Bearer (never fall through to admin-cookie).
    assert auth_mod.required_scope("POST", "/api/mcp") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/mcp") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/mcp/") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/mcp/session") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/workspaces") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/workspaces/alpha/remove") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/tags") == "tag:manage"
    assert auth_mod.required_scope_policy("POST", "/api/tags/remove") == ("tag:manage",)
    assert auth_mod.required_scope("GET", "/api/views/123") == "memory:read"
    assert auth_mod.required_scope("PATCH", "/api/views/123") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/organization") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/admin/organization/diagnostics") == "__admin_cookie__"


def test_mcp_tool_scope_escalation() -> None:
    assert auth_mod.mcp_tool_scope(b"") is None
    assert (
        auth_mod.mcp_tool_scope(
            b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
        )
        is None
    )
    assert (
        auth_mod.mcp_tool_scope(
            b'{"method":"tools/call","params":{"name":"memory_search"}}'
        )
        is None
    )
    assert (
        auth_mod.mcp_tool_scope(
            b'{"method":"tools/call","params":{"name":"memory_store"}}'
        )
        == "memory:write"
    )
    assert (
        auth_mod.mcp_tool_scope(
            b'{"method":"tools/call","params":{"name":"memory_delete"}}'
        )
        == "memory:delete"
    )


def test_mcp_tool_scope_batch_uses_strictest_scope() -> None:
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_search"},
        },
    ]
    assert auth_mod.mcp_tool_scope(json.dumps(batch).encode()) is None

    batch.append(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_store"},
        }
    )
    assert auth_mod.mcp_tool_scope(json.dumps(batch).encode()) == "memory:write"

    batch.append(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "memory_delete"},
        }
    )
    assert auth_mod.mcp_tool_scope(json.dumps(batch).encode()) == "memory:delete"
    assert auth_mod.mcp_tool_scope(b"[]") is None


def test_mcp_organization_tool_scopes_preserve_independent_capabilities() -> None:
    one = {"method": "tools/call", "params": {"name": "memory_workspace_create"}}
    two = {"method": "tools/call", "params": {"name": "memory_tag_create"}}
    assert auth_mod.mcp_tool_scopes(json.dumps(one).encode()) == {"workspace:manage"}
    assert auth_mod.mcp_tool_scopes(json.dumps([one, two]).encode()) == {"workspace:manage", "tag:manage"}


def test_mcp_allowed_hosts_is_configurable(monkeypatch) -> None:
    monkeypatch.delenv("MEMORY_MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("MEMORY_PUBLIC_BASE_URL", raising=False)
    defaults = app_mod.mcp_allowed_hosts()
    assert "localhost" in defaults
    assert "llmcontext.duckdns.org" in defaults

    monkeypatch.setenv(
        "MEMORY_MCP_ALLOWED_HOSTS",
        "memory.example.com:8443,10.0.0.5,memory.example.com:8443",
    )
    monkeypatch.setenv("MEMORY_PUBLIC_BASE_URL", "https://memory.example.com")
    hosts = app_mod.mcp_allowed_hosts()
    assert "memory.example.com:8443" in hosts
    assert hosts.count("memory.example.com:8443") == 1
    assert "10.0.0.5" in hosts
    assert "10.0.0.5:*" in hosts
    assert "memory.example.com" in hosts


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


def test_api_me_reports_effective_bearer_capabilities_over_admin_cookie(authed_client) -> None:
    assert authed_client.post(
        "/api/login", json={"username": "admin", "password": "test-admin-pw"}
    ).json()["ok"]
    rec, plaintext = TokenStore().create(
        name="tag-manager",
        scopes=["memory:read", "tag:manage"],
        memory_access="all",
        workspace_access="selected",
        allowed_workspaces=["alpha"],
    )
    response = authed_client.get(
        "/api/me", headers={"Authorization": f"Bearer {plaintext}"}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["kind"] == "token"
    assert data["username"] == rec.name
    assert data["role"] is None
    assert data["scopes"] == ["memory:read", "tag:manage"]
    assert data["permissions"] == ["tag:manage"]
    assert data["workspace_access"] == "selected"
    assert data["allowed_workspaces"] == ["alpha"]
    assert data["capabilities"]["tag:manage"] is True
    assert data["capabilities"]["memory:write"] is False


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


# ── Memory access scoping ─────────────────────────────────────────────────
def test_memory_access_normalize() -> None:
    from memory_mcp.web.api_tokens import (
        DEFAULT_MEMORY_ACCESS,
        AuthIdentity,
        normalize_memory_access,
    )

    assert DEFAULT_MEMORY_ACCESS == "own"
    assert normalize_memory_access(None) == "own"
    assert normalize_memory_access("own") == "own"
    assert normalize_memory_access("ALL") == "all"
    with pytest.raises(ValueError):
        normalize_memory_access("bogus")


def test_token_memory_access_roundtrip(store) -> None:
    rec, _pt = store.create(
        name="own", scopes=["memory:read", "memory:write"], memory_access="own"
    )
    assert rec.memory_access == "own"
    assert rec.to_public_dict()["memory_access"] == "own"
    assert store.get(rec.id).memory_access == "own"

    upd = store.update(rec.id, memory_access="all")
    assert upd is not None and upd.memory_access == "all"
    assert store.get(rec.id).memory_access == "all"


def test_token_allowlists_roundtrip(store) -> None:
    rec, _pt = store.create(
        name="limited",
        scopes=["memory:read"],
        allowed_projects=["memory", " memory "],
        allowed_tags=["alpha", "alpha", ""],
        allowed_memory_scopes=["global"],
    )
    assert rec.allowed_projects == ["memory"]
    assert rec.workspace_access == "selected"
    assert rec.allowed_workspaces == ["memory"]
    assert rec.allowed_tags == ["alpha"]
    assert rec.allowed_tag_slugs == ["alpha"]
    assert rec.allowed_memory_scopes == ["global"]
    got = store.get(rec.id)
    assert got is not None
    assert got.allowed_projects == ["memory"]
    assert got.to_public_dict()["allowed_tags"] == ["alpha"]

    cleared = store.update(rec.id, allowed_projects=[])
    assert cleared is not None
    assert cleared.allowed_projects == []
    assert cleared.workspace_access == "all"
    assert cleared.allowed_workspaces == []
    assert store.get(rec.id).allowed_tags == ["alpha"]

    with pytest.raises(ValueError):
        store.create(
            name="bad-scope",
            scopes=["memory:read"],
            allowed_memory_scopes=["nope"],
        )


def test_token_workspace_access_defaults_and_legacy_migration(store) -> None:
    from memory_mcp.web.api_tokens import _doc_to_record

    fresh, _ = store.create(name="fresh", scopes=["memory:read"])
    assert fresh.workspace_access == "selected"
    assert fresh.allowed_workspaces == []

    legacy_limited = _doc_to_record({
        "_id": "legacy_limited", "scopes": ["memory:read"],
        "allowed_projects": ["memory", "research"],
    })
    assert legacy_limited.workspace_access == "selected"
    assert legacy_limited.allowed_workspaces == ["memory", "research"]
    assert legacy_limited.allowed_projects == ["memory", "research"]

    legacy_unrestricted = _doc_to_record({
        "_id": "legacy_all", "scopes": ["memory:read"], "allowed_projects": [],
    })
    assert legacy_unrestricted.workspace_access == "all"
    assert legacy_unrestricted.allowed_workspaces == []

    canonical_tags = _doc_to_record({
        "_id": "legacy_tags", "scopes": ["memory:read"],
        "allowed_tags": ["Critical Tag"], "allowed_tag_slugs": ["priority"],
    })
    assert canonical_tags.allowed_tag_slugs == ["priority"]


def test_token_workspace_access_semantics_and_legacy_updates(store) -> None:
    selected, _ = store.create(
        name="selected-empty", scopes=["memory:read"],
        workspace_access="selected", allowed_workspaces=[],
    )
    assert selected.workspace_access == "selected"
    assert selected.allowed_workspaces == []

    unrestricted, _ = store.create(
        name="all", scopes=["memory:read"], workspace_access="all",
        allowed_workspaces=["ignored"],
    )
    assert unrestricted.workspace_access == "all"
    assert unrestricted.allowed_workspaces == []
    assert unrestricted.allowed_projects == []

    legacy, _ = store.create(
        name="legacy-allowlist", scopes=["memory:read"], allowed_projects=["memory"]
    )
    assert legacy.workspace_access == "selected"
    assert legacy.allowed_workspaces == ["memory"]
    cleared = store.update(legacy.id, allowed_projects=[])
    assert cleared.workspace_access == "all"
    assert cleared.allowed_workspaces == []

    updated_all = store.update(
        selected.id, workspace_access="all", allowed_workspaces=["ignored"]
    )
    assert updated_all.workspace_access == "all"
    assert updated_all.allowed_workspaces == []

    empty_selected = store.update(
        unrestricted.id, workspace_access="selected", allowed_workspaces=[]
    )
    assert empty_selected.workspace_access == "selected"
    assert empty_selected.allowed_workspaces == []


def test_identity_memory_owner() -> None:
    from memory_mcp.web.api_tokens import AuthIdentity

    admin = AuthIdentity(kind="admin", name="admin", scopes=[])
    assert admin.memory_owner() is None

    full = AuthIdentity(
        kind="token", name="t", scopes=["memory:read"], token_id="tok_1",
        memory_access="all",
    )
    assert full.memory_owner() is None

    own = AuthIdentity(
        kind="token", name="t", scopes=["memory:read"], token_id="tok_1",
        memory_access="own",
    )
    assert own.memory_owner() == "tok_1"


def test_required_scope_archive_routes() -> None:
    assert auth_mod.required_scope("POST", "/api/memories/abc/archive") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/abc/unarchive") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/bulk-archive") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/bulk-unarchive") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/purge-archived") == "memory:delete"
    assert auth_mod.required_scope("POST", "/api/memories/bulk-edit") == "memory:write"
    assert auth_mod.required_scope("GET", "/api/memories/x/history") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/memories/x/restore") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/x/link") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/x/unlink") == "memory:write"
    assert auth_mod.required_scope("GET", "/api/memories/x/related") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/graph") == "memory:read"
    assert auth_mod.required_scope("GET", "/api/tags") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/tags/rename") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/tags/delete") == "memory:write"
    assert auth_mod.required_scope_policy("POST", "/api/tags/rename") == (
        "memory:write", "tag:manage"
    )
    assert auth_mod.required_scope_policy("POST", "/api/tags/delete") == (
        "memory:write", "tag:manage"
    )
    assert auth_mod.required_scope("POST", "/api/memories/merge") == "memory:write"
    assert auth_mod.required_scope("POST", "/api/memories/batch") == "memory:read"
    assert auth_mod.required_scope("POST", "/api/memories/not-a-route") == (
        auth_mod.UNKNOWN_ROUTE_SCOPE
    )
    assert auth_mod.required_scope("PUT", "/api/memories/abc") == (
        auth_mod.UNKNOWN_ROUTE_SCOPE
    )


def test_create_token_api_memory_access(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "own", "preset": "read_write", "memory_access": "own"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["token"]["memory_access"] == "own"
    tid = data["token"]["id"]

    listed = authed_client.get("/api/tokens").json()
    assert listed["tokens"][0]["memory_access"] == "own"

    upd = authed_client.patch(f"/api/tokens/{tid}", json={"memory_access": "all"})
    assert upd.json()["token"]["memory_access"] == "all"

    bad = authed_client.patch(f"/api/tokens/{tid}", json={"memory_access": "bogus"})
    assert bad.json()["ok"] is False


def test_create_token_api_workspace_access(authed_client) -> None:
    created = authed_client.post(
        "/api/tokens",
        json={
            "name": "workspace-limited", "preset": "read",
            "workspace_access": "selected", "allowed_workspaces": ["alpha"],
        },
    ).json()["token"]
    assert created["workspace_access"] == "selected"
    assert created["allowed_workspaces"] == ["alpha"]
    assert created["allowed_projects"] == ["alpha"]

    listed = authed_client.get("/api/tokens").json()["tokens"]
    assert next(token for token in listed if token["id"] == created["id"])["allowed_workspaces"] == ["alpha"]

    updated = authed_client.patch(
        f"/api/tokens/{created['id']}",
        json={"workspace_access": "selected", "allowed_workspaces": []},
    ).json()["token"]
    assert updated["workspace_access"] == "selected"
    assert updated["allowed_workspaces"] == []


def test_create_token_api_allowlists(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={
            "name": "limited",
            "preset": "read_write",
            "allowed_projects": ["memory"],
            "allowed_tags": ["cloud"],
            "allowed_memory_scopes": ["project"],
        },
    )
    assert r.status_code == 200
    tok = r.json()["token"]
    assert tok["allowed_projects"] == ["memory"]
    assert tok["workspace_access"] == "selected"
    assert tok["allowed_workspaces"] == ["memory"]
    assert tok["allowed_tags"] == ["cloud"]
    assert tok["allowed_memory_scopes"] == ["project"]
    tid = tok["id"]

    listed = authed_client.get("/api/tokens").json()["tokens"]
    saved = next(row for row in listed if row["id"] == tid)
    assert saved["allowed_projects"] == ["memory"]

    upd = authed_client.patch(f"/api/tokens/{tid}", json={"allowed_projects": []})
    assert upd.json()["token"]["allowed_projects"] == []
    assert upd.json()["token"]["workspace_access"] == "all"
    assert upd.json()["token"]["allowed_workspaces"] == []
    assert upd.json()["token"]["allowed_tags"] == ["cloud"]

    bad = authed_client.post(
        "/api/tokens",
        json={
            "name": "bad",
            "preset": "read",
            "allowed_memory_scopes": ["nope"],
        },
    )
    assert bad.json()["ok"] is False


def test_create_token_defaults_to_own(authed_client) -> None:
    """New tokens default to own-memory scoping unless 'all' is requested."""
    r = authed_client.post("/api/tokens", json={"name": "d", "preset": "read_write"})
    assert r.json()["token"]["memory_access"] == "own"
    assert r.json()["token"]["workspace_access"] == "selected"
    assert r.json()["token"]["allowed_workspaces"] == []

    r2 = authed_client.post(
        "/api/tokens", json={"name": "d2", "preset": "read_write", "memory_access": "all"}
    )
    assert r2.json()["token"]["memory_access"] == "all"
    assert r2.json()["token"]["workspace_access"] == "selected"


def test_token_expiring(store) -> None:
    now = int(time.time())
    store.create(name="soon", scopes=["memory:read"], expires_at=now + 3 * 86400)
    store.create(name="later", scopes=["memory:read"], expires_at=now + 60 * 86400)
    store.create(name="never", scopes=["memory:read"])
    store.create(name="past", scopes=["memory:read"], expires_at=now - 86400)

    names = [r.name for r in store.expiring(days=7)]
    assert names == ["soon"]
    assert [r.name for r in store.expiring(days=7, include_expired=True)] == ["past", "soon"]


def test_tokens_expiring_api(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens", json={"name": "expiring-soon", "preset": "read", "expires_in_days": 3}
    )
    assert r.json()["ok"] is True
    ex = authed_client.get("/api/tokens/expiring?days=7").json()
    assert ex["ok"] is True
    assert any(t["name"] == "expiring-soon" for t in ex["tokens"])
    # A 1-day window should exclude it.
    assert authed_client.get("/api/tokens/expiring?days=1").json()["tokens"] == []


def test_token_usage_counters(store) -> None:
    rec, pt = store.create(name="u", scopes=["memory:read"])
    for _ in range(3):
        assert store.verify(pt, client_ip="1.2.3.4") is not None
    assert store.usage_totals(days=30).get(rec.id) == 3
    series = store.usage_series(rec.id, days=30)
    assert sum(d["requests"] for d in series) == 3


def test_tokens_usage_api(authed_client) -> None:
    r = authed_client.post("/api/tokens", json={"name": "u", "preset": "read"})
    tid = r.json()["token"]["id"]
    pt = r.json()["token"]["token"]
    for _ in range(2):
        authed_client.get("/api/memories", headers={"Authorization": f"Bearer {pt}"})
    data = authed_client.get("/api/tokens/usage?days=30").json()
    assert data["ok"] is True
    assert data["totals"].get(tid, 0) >= 2
    # list_tokens also surfaces usage
    assert authed_client.get("/api/tokens").json()["usage"].get(tid, 0) >= 2


def test_webhook_fire_without_url(monkeypatch, tmp_path) -> None:
    from memory_mcp import webhooks

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MEMORY_WEBHOOK_URL", raising=False)
    results = webhooks.fire("unit-test", {"x": 1})
    assert len(results) == 1
    assert results[0]["skipped"] is True and results[0]["ok"] is False
    assert any(e["event"] == "unit-test" for e in webhooks.recent(20))


def test_webhooks_api(authed_client, monkeypatch) -> None:
    monkeypatch.delenv("MEMORY_WEBHOOK_URL", raising=False)
    r = authed_client.get("/api/webhooks").json()
    assert r["ok"] is True and r["configured"] is False
    assert r["managed"] == [] and "memory.stored" in r["events"]
    t = authed_client.post("/api/webhooks/test").json()
    assert t["ok"] is True and t["deliveries"][0]["skipped"] is True


def test_users_api(authed_client) -> None:
    r = authed_client.get("/api/users").json()
    assert r["ok"] is True and r["users"] == []
    assert set(r["roles"]) == {"admin", "editor", "viewer"}

    c = authed_client.post(
        "/api/users", json={"username": "eve", "password": "pw", "role": "viewer"}
    )
    assert c.json()["ok"] is True and c.json()["user"]["role"] == "viewer"

    dup = authed_client.post("/api/users", json={"username": "eve", "password": "pw"})
    assert dup.json()["ok"] is False

    u = authed_client.patch("/api/users/eve", json={"role": "editor"}).json()
    assert u["user"]["role"] == "editor"

    assert authed_client.delete("/api/users/eve").json()["ok"] is True


def test_viewer_role_enforced(tmp_path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod
    from memory_mcp.web.users import UserStore

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "admin-pw")
    UserStore().create(username="vic", password="vpw", role="viewer")
    client = TestClient(app_mod.app)
    login = client.post("/api/login", json={"username": "vic", "password": "vpw"})
    assert login.json()["ok"] is True
    assert login.json()["username"] == "vic"
    assert login.json()["role"] == "viewer"
    me = client.get("/api/me").json()
    assert me["username"] == "vic" and me["role"] == "viewer"
    assert me["kind"] == "user"
    assert me["scopes"] == ["memory:read"]
    assert me["permissions"] == []
    assert me["workspace_access"] == "selected"
    assert me["allowed_workspaces"] == []
    assert not me["capabilities"]["memory:write"]
    assert client.get("/api/memories").status_code == 200  # read allowed
    assert client.post("/api/memories", json={"content": "x"}).status_code == 403  # write denied
    assert client.get("/api/config").status_code == 403  # admin-only
    assert client.post("/api/logout").status_code == 200  # any session can sign out
    assert client.get("/api/memories").status_code == 401



_MCP_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "ops-test", "version": "0"},
    },
}


def test_mcp_initialize_bearer_ok_unauth_401(authed_client) -> None:
    """Valid Bearer gets JSON-RPC initialize; missing token stays 401."""
    r_tok = authed_client.post(
        "/api/tokens",
        json={"name": "mcp-client", "preset": "full_memory"},
    )
    assert r_tok.status_code == 200
    pt = r_tok.json()["token"]["token"]

    # Lifespan starts the Streamable HTTP session manager.
    with TestClient(app_mod.app) as bare:
        unauth = bare.post(
            "/api/mcp",
            json=_MCP_INIT,
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        assert unauth.status_code == 401

        ok = bare.post(
            "/api/mcp",
            json=_MCP_INIT,
            headers={
                "Authorization": f"Bearer {pt}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body.get("jsonrpc") == "2.0"
        assert "result" in body
        assert body["result"].get("serverInfo", {}).get("name") or body["result"].get(
            "protocolVersion"
        )


def test_mcp_tools_call_write_requires_scope(authed_client) -> None:
    r_tok = authed_client.post(
        "/api/tokens",
        json={"name": "ro-mcp", "preset": "read"},
    )
    pt = r_tok.json()["token"]["token"]
    with TestClient(app_mod.app) as bare:
        denied = bare.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "memory_store", "arguments": {"content": "x"}},
            },
            headers={
                "Authorization": f"Bearer {pt}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        assert denied.status_code == 403
        assert "memory:write" in denied.json()["error"]


def test_mcp_batch_delete_requires_delete_scope(authed_client) -> None:
    r_tok = authed_client.post(
        "/api/tokens",
        json={"name": "ro-batch", "preset": "read"},
    )
    pt = r_tok.json()["token"]["token"]
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_delete", "arguments": {"memory_id": "x"}},
        },
    ]
    with TestClient(app_mod.app) as bare:
        denied = bare.post(
            "/api/mcp",
            json=batch,
            headers={
                "Authorization": f"Bearer {pt}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        assert denied.status_code == 403
        assert "memory:delete" in denied.json()["error"]


# ── B2: legacy SHA-256 lazy migration ────────────────────────────────────
def _seed_legacy(store, plaintext: str, token_id: str = "tok_legacy01") -> str:
    """Seed a pre-migration DB row whose hash is bare SHA-256 of the plaintext."""
    import hashlib
    import sqlite3
    from contextlib import closing

    from memory_mcp.web.api_tokens import _hash_sha256

    legacy_hash = _hash_sha256(plaintext)
    with closing(sqlite3.connect(str(store.path))) as conn, conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS api_tokens (
                 id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
                 token_prefix TEXT NOT NULL, scopes TEXT NOT NULL, expires_at INTEGER,
                 created_at INTEGER NOT NULL, revoked_at INTEGER, last_used_at INTEGER,
                 last_used_ip TEXT, allowed_ips TEXT, created_by TEXT NOT NULL)"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO api_tokens VALUES "
            "(?, 'old', ?, 'mem_tok_l…', '[\"memory:read\"]', NULL, ?, NULL, NULL, "
            "NULL, '[]', 'admin')",
            (token_id, legacy_hash, int(time.time())),
        )
    return legacy_hash


def test_legacy_sha256_token_verifies_and_upgrades(store) -> None:
    plaintext = "mem_tok_legacy01_oldsecret"
    _seed_legacy(store, plaintext)

    rec = store.verify(plaintext, client_ip="1.2.3.4")
    assert rec is not None and rec.id == "tok_legacy01"

    upgraded = store.get("tok_legacy01")
    assert upgraded.token_hash.startswith("pbkdf2")
    assert upgraded.token_hash != plaintext
    # The upgraded row keeps authenticating with the same plaintext.
    assert store.verify(plaintext) is not None


def test_legacy_sha256_wrong_secret_fails_and_stays_legacy(store) -> None:
    plaintext = "mem_tok_legacy01_oldsecret"
    legacy_hash = _seed_legacy(store, plaintext)

    assert store.verify("mem_tok_legacy01_wrong") is None
    assert store.get("tok_legacy01").token_hash == legacy_hash  # not upgraded


# ── B3: scope_acl flag ───────────────────────────────────────────────────
def test_scope_acl_create_roundtrip(store) -> None:
    rec, _pt = store.create(name="acl", scopes=["memory:read"], scope_acl=True)
    assert rec.scope_acl == 1
    assert store.get(rec.id).scope_acl == 1
    assert rec.to_public_dict()["scope_acl"] is True

    off, _pt2 = store.create(name="noacl", scopes=["memory:read"])
    assert store.get(off.id).scope_acl == 0
    assert off.to_public_dict()["scope_acl"] is False


def test_scope_acl_update_roundtrip(store) -> None:
    rec, _pt = store.create(name="flip", scopes=["memory:read"])
    assert store.update(rec.id, scope_acl=True).scope_acl == 1
    # Omitting the flag must not change it.
    assert store.update(rec.id, memory_access="all").scope_acl == 1
    assert store.update(rec.id, scope_acl=False).scope_acl == 0


def test_scope_acl_column_migration_on_old_db(token_dir) -> None:
    """A tokens.db created before scope_acl gets the column via guarded ALTER."""
    import sqlite3
    from contextlib import closing

    path = token_dir / "tokens.db"
    with closing(sqlite3.connect(str(path))) as conn, conn:
        conn.execute(
            """CREATE TABLE api_tokens (
                 id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
                 token_prefix TEXT NOT NULL, scopes TEXT NOT NULL, expires_at INTEGER,
                 created_at INTEGER NOT NULL, revoked_at INTEGER, last_used_at INTEGER,
                 last_used_ip TEXT, allowed_ips TEXT, created_by TEXT NOT NULL,
                 memory_access TEXT NOT NULL DEFAULT 'own')"""
        )
    store = TokenStore()
    rec, pt = store.create(name="post", scopes=["memory:read"], scope_acl=True)
    assert store.get(rec.id).scope_acl == 1
    assert store.verify(pt) is not None


def test_create_token_api_scope_acl(authed_client) -> None:
    r = authed_client.post(
        "/api/tokens",
        json={"name": "acl", "preset": "read", "scope_acl": True},
    )
    assert r.status_code == 200
    tok = r.json()["token"]
    assert tok["scope_acl"] is True
    tid = tok["id"]

    listed = authed_client.get("/api/tokens").json()["tokens"]
    assert next(t for t in listed if t["id"] == tid)["scope_acl"] is True

    off = authed_client.patch(f"/api/tokens/{tid}", json={"scope_acl": False})
    assert off.status_code == 200
    assert off.json()["token"]["scope_acl"] is False
