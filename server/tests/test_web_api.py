# ruff: noqa: EXE002
"""Tests for the web UI API (FastAPI app in memory_mcp.web.app).

These hit the JSON endpoints via FastAPI's TestClient. MongoDB/R2 are mocked
with the same in-memory stand-ins used by test_store.py (mongomock + FakeR2).
Config is redirected to a temp dir so tests never touch ~/.config/memory.

Run: `pytest tests/test_web_api.py` from server/.
"""

from __future__ import annotations

import json

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from memory_mcp.web import app as app_mod  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A TestClient with config redirected to a temp dir (clean slate)."""
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    return TestClient(app_mod.app)


@pytest.fixture(autouse=True)
def _reset_login_rate_limits():
    """Reset the in-memory login rate limiter after every test."""
    from memory_mcp.web import auth as _auth

    yield
    _auth.reset_login_limiter_for_tests()


# ── Static / health / schema ──────────────────────────────────────────────
def test_health(client) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_index_serves_html(client) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "<html" in r.text.lower()
    assert "memory" in r.text


def test_organization_ui_flag_defaults_off_and_is_injected(client, monkeypatch) -> None:
    monkeypatch.delenv("MEMORY_ORG_UI", raising=False)
    assert 'data-memory-org-ui="0"' in client.get("/").text
    monkeypatch.setenv("MEMORY_ORG_UI", "true")
    assert 'data-memory-org-ui="1"' in client.get("/").text


def test_index_assets_use_serve_time_version(client) -> None:
    """`/` injects a computed ?v= so UI deploys never go stale."""
    from memory_mcp.web import app as app_mod

    v = app_mod._asset_version()
    assert len(v) == 10
    text = client.get("/").text
    for asset in ("styles.css", "redesign.css", "memory-route-state.js", "app.js"):
        assert f"{asset}?v={v}" in text
    # stable across requests
    assert f"app.js?v={v}" in client.get("/").text



def test_schema_lists_all_fields(client) -> None:
    r = client.get("/api/schema")
    assert r.status_code == 200
    data = r.json()
    attrs = [f["attr"] for f in data["fields"]]
    # The four required fields must be present.
    for required in ("mongodb_uri", "r2_account_id", "r2_access_key_id", "r2_secret_access_key"):
        assert required in attrs
    assert "types" in data and "scopes" in data
    assert "defaults" in data


def test_static_assets_served(client) -> None:
    for path in (
        "styles.css", "redesign.css", "app.js", "memory-route-state.js", "sample-design.css",
        "sample-design.html", "sw.js", "manifest.webmanifest",
    ):
        r = client.get(f"/static/{path}")
        assert r.status_code == 200
        assert len(r.text) > 0


def test_sample_redirects_to_static_mock(client) -> None:
    r = client.get("/sample", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/static/sample-design.html"
    page = client.get("/static/sample-design.html")
    assert page.status_code == 200
    assert 'href="styles.css"' in page.text
    assert 'href="sample-design.css"' in page.text


# ── Config endpoints ──────────────────────────────────────────────────────
def test_get_config_when_empty(client) -> None:
    r = client.get("/api/config")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["complete"] is False
    assert "MONGODB_URI" in data["missing"]
    assert "MongoDB ✗" in data["status_line"]


def test_save_config_writes_file_with_secure_perms(client, tmp_path) -> None:
    body = {
        "mongodb_uri": "mongodb://u:p@cluster.example/",
        "r2_account_id": "acct",
        "r2_access_key_id": "keyid",
        "r2_secret_access_key": "secret",
        "r2_bucket": "my-bucket",
    }
    r = client.post("/api/config", json=body)
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    cfg_path = tmp_path / "config.toml"
    assert data["path"] == str(cfg_path)
    assert cfg_path.exists()
    # File should be mode 0600 on POSIX.
    import os
    if os.name == "posix":
        mode = cfg_path.stat().st_mode & 0o777
        assert mode == 0o600


def test_save_config_allows_partial_mongo_only(client, tmp_path) -> None:
    """Mongo can be saved (and later tested) before R2 is filled in."""
    r = client.post("/api/config", json={"mongodb_uri": "mongodb://x"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["complete"] is False
    assert "R2_ACCOUNT_ID" in data["missing"]
    # Credential landed in SQLite store under the temp config dir.
    from memory_mcp.config import Config

    cfg = Config.load(allow_partial=True)
    assert cfg.mongodb_uri == "mongodb://x"


def test_save_config_strips_spaces_from_mongodb_uri(client) -> None:
    """Common paste error: space after user: in Atlas URI."""
    r = client.post(
        "/api/config",
        json={"mongodb_uri": "mongodb+srv://test11: test11@host.mongodb.net"},
    )
    assert r.status_code == 200
    assert r.json()["ok"] is True
    from memory_mcp.config import Config

    cfg = Config.load(allow_partial=True)
    assert cfg.mongodb_uri == "mongodb+srv://test11:test11@host.mongodb.net"


def test_get_config_masks_secrets(client) -> None:
    client.post("/api/config", json={
        "mongodb_uri": "mongodb://user:supersecret@host/",
        "r2_account_id": "acct",
        "r2_access_key_id": "AKIAKEY",
        "r2_secret_access_key": "shhhtopsecret",
    })
    r = client.get("/api/config")
    body = r.text
    assert "supersecret" not in body
    assert "shhhtopsecret" not in body
    # Masked values keep their length annotation.
    assert "chars" in body


def test_get_raw_config_unmasked_for_form(client) -> None:
    client.post("/api/config", json={
        "mongodb_uri": "mongodb://user:supersecret@host/",
        "r2_account_id": "acct",
        "r2_access_key_id": "AKIAKEY",
        "r2_secret_access_key": "shhhtopsecret",
    })
    r = client.get("/api/config/raw")
    data = r.json()
    assert data["ok"] is True
    assert data["values"]["mongodb_uri"] == "mongodb://user:supersecret@host/"
    assert data["values"]["r2_secret_access_key"] == "shhhtopsecret"


def test_config_wrangler_endpoint_when_cli_missing(client) -> None:
    r = client.get("/api/config/wrangler")
    data = r.json()
    assert data["ok"] is False
    assert "wrangler" in data["error"].lower()


def test_config_from_wrangler_sets_ai_account(client, tmp_path, monkeypatch) -> None:
    from memory_mcp.config import Config
    from memory_mcp.wrangler_creds import WranglerAccount, WranglerDiscovery

    disc = WranglerDiscovery(
        logged_in=True,
        email="devs@example.com",
        token="cfoat_secret",
        env_overrides=["CF_API_TOKEN"],
        used_clean_env=True,
        accounts=[
            WranglerAccount(id="aiacct", name="AI", ai_status="ok", ai_dims=768)
        ],
    )
    monkeypatch.setattr("memory_mcp.wrangler_creds.discover", lambda **k: disc)
    r = client.post("/api/config/from-wrangler", json={})
    data = r.json()
    assert data["ok"] is True
    assert data["cf_account_id"] == "aiacct"
    assert data["embedding_provider"] == "cloudflare"
    assert "cfoat_secret" not in r.text
    cfg = Config.load(allow_partial=True)
    assert cfg.cf_account_id == "aiacct"
    assert cfg.cf_api_token == ""


def test_index_includes_from_wrangler_button(client) -> None:
    r = client.get("/")
    assert r.status_code == 200
    # app.js builds the button into the Semantic search card.
    js = client.get("/static/app.js").text
    assert 'btn.id = "from-wrangler"' in js
    assert '$("#from-wrangler")' in js


def test_config_path_endpoint(client, tmp_path) -> None:
    r = client.get("/api/config/path")
    data = r.json()
    assert data["ok"] is True
    assert data["path"] == str(tmp_path / "config.toml")
    assert data["exists"] is False
    # After saving, exists flips.
    client.post("/api/config", json={
        "mongodb_uri": "mongodb://x", "r2_account_id": "a",
        "r2_access_key_id": "k", "r2_secret_access_key": "s",
    })
    assert client.get("/api/config/path").json()["exists"] is True


def test_derive_endpoint(client) -> None:
    r = client.post("/api/derive-endpoint", json={"account_id": "acct123", "endpoint": ""})
    assert r.json()["endpoint"] == "https://acct123.r2.cloudflarestorage.com"
    r = client.post("/api/derive-endpoint", json={"account_id": "acct123", "endpoint": "https://custom/"})
    assert r.json()["endpoint"] == "https://custom"


# ── Test endpoints ────────────────────────────────────────────────────────
def test_test_missing_config_returns_error(client) -> None:
    r = client.post("/api/test", json={"target": "mongo"})
    data = r.json()
    assert data["ok"] is False
    assert "MONGODB_URI" in data["missing"]


def test_test_unknown_target(client) -> None:
    r = client.post("/api/test", json={"target": "bogus"})
    assert r.json()["ok"] is False


# ── Memories endpoints (mocked store) ─────────────────────────────────────
@pytest.fixture
def web_with_store(store, tmp_path, monkeypatch):
    """Wire the in-memory store into the web app's _store() factory.

    `store` is the conftest fixture returning (MemoryStore, FakeR2). We also
    save its cfg to disk so the web app's Config.load() finds it, and back the
    audit store with mongomock so mutation endpoints never hit a real Mongo.
    """
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    s, fake_r2 = store
    # Persist the fake config so Config.load() inside the app resolves it.
    # MEMORY_CONFIG_DIR is a temp dir (autouse + this fixture) so this cannot
    # clobber ~/.config/memory.
    s._cfg.save()
    # Force the app to use our store for every request, and back the audit
    # store with mongomock so mutation endpoints never hit a real Mongo.
    monkeypatch.setattr(app_mod, "_store", lambda: s)
    import mongomock  # type: ignore[import-not-found]
    from memory_mcp.web.audit import AuditStore

    a_store = AuditStore(s._cfg, mongo_client=mongomock.MongoClient())
    monkeypatch.setattr(app_mod, "_audit", lambda: a_store)
    return TestClient(app_mod.app), s


def test_api_guide_is_public(client) -> None:
    r = client.get("/api/guide")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    guide = data["guide"]
    assert "endpoints" in guide
    assert guide["auth"]["header"].startswith("Authorization")
    assert any(e["path"] == "/api/memories" for e in guide["endpoints"])


def test_skill_prompt_json_and_text(client) -> None:
    r = client.get("/api/skill-prompt")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    prompt = data["prompt"]
    assert "remote-memory" in prompt or "memory" in prompt.lower()
    assert "Authorization" in prompt
    assert "PATCH" in prompt
    assert "ALWAYS-ON" in prompt
    assert "preference" in prompt.lower()
    assert "End-of-task" in prompt or "end of every substantial task" in prompt.lower()
    assert prompt.lstrip().startswith("---")
    assert data["base_url"]

    r2 = client.get("/api/skill-prompt?format=text")
    assert r2.status_code == 200
    assert "text/markdown" in r2.headers.get("content-type", "")
    assert "GET" in r2.text and "/api/memories" in r2.text
    assert "PATCH" in r2.text
    assert "ALWAYS-ON" in r2.text
    assert "End-of-task" in r2.text


def test_api_guide_includes_patch_update(client) -> None:
    r = client.get("/api/guide")
    assert r.status_code == 200
    guide = r.json()["guide"]
    methods = {(e["method"], e["path"]) for e in guide["endpoints"]}
    assert ("PATCH", "/api/memories/{memory_id}") in methods
    write_scope = next(s for s in guide["auth"]["scopes"] if s["scope"] == "memory:write")
    assert any("PATCH" in a for a in write_scope["allows"])


def test_api_guide_documents_opt_in_organization_permissions(client) -> None:
    guide = client.get("/api/guide").json()["guide"]
    scopes = {entry["scope"]: entry for entry in guide["auth"]["scopes"]}
    for scope in ("workspace:manage", "tag:manage"):
        assert scopes[scope]["opt_in"] is True
        assert "memory:read" in scopes[scope]["requires"]
        assert "memory:write" in scopes[scope]["does_not_imply"]
    prompt = client.get("/api/skill-prompt").json()["prompt"]
    assert "MEMORY_ORG_API=1" in prompt
    assert "__unassigned__" in prompt


def test_api_guide_documents_only_live_routes(client) -> None:
    import re

    from fastapi.routing import APIRoute, Mount

    guide = client.get("/api/guide").json()["guide"]
    mounts = [r for r in app_mod.app.routes if isinstance(r, Mount)]

    def resolves(method: str, path: str) -> bool:
        for mount in mounts:
            prefix = mount.path.rstrip("/")
            if path == mount.path or path.startswith(prefix + "/"):
                return True
        for route in app_mod.app.routes:
            if not isinstance(route, APIRoute) or method not in route.methods:
                continue
            pattern = "^" + re.sub(r"\{[^/]+\}", "[^/]+", route.path) + "$"
            if re.match(pattern, path):
                return True
        return False

    missing = [
        (e["method"], e["path"])
        for e in guide["endpoints"]
        if not resolves(e["method"], e["path"])
    ]
    assert not missing, missing


def test_api_guide_includes_memory_maintenance(client) -> None:
    guide = client.get("/api/guide").json()["guide"]
    methods = {(e["method"], e["path"]) for e in guide["endpoints"]}
    for item in [
        ("GET", "/api/ready"),
        ("GET", "/api/memories/{memory_id}/history"),
        ("GET", "/api/memories/{memory_id}/history/{version}"),
        ("POST", "/api/memories/{memory_id}/restore"),
        ("POST", "/api/memories/{memory_id}/link"),
        ("POST", "/api/memories/{memory_id}/unlink"),
        ("GET", "/api/memories/{memory_id}/related"),
        ("GET", "/api/graph"),
        ("GET", "/api/memories/duplicates"),
        ("POST", "/api/memories/merge"),
        ("POST", "/api/memories/bulk-edit"),
        ("GET", "/api/tags"),
        ("POST", "/api/tags/rename"),
        ("POST", "/api/tags/delete"),
    ]:
        assert item in methods, item
    listing = next(e for e in guide["endpoints"] if e["path"] == "/api/memories" and e["method"] == "GET")
    assert "after" in listing["request"]["query"]
    assert "next_cursor" in listing["response_ok"]
    prompt = client.get("/api/skill-prompt").json()["prompt"]
    for needle in ("/history", "/restore", "/link", "duplicates", "/merge", "next_cursor", "expected_version"):
        assert needle in prompt, needle


def test_api_guide_includes_mcp_and_llm_quickstart(client) -> None:
    r = client.get("/api/guide")
    guide = r.json()["guide"]
    assert "mcp" in guide
    assert guide["mcp"]["transport"] == "http"
    assert guide["mcp"]["url"].endswith("/api/mcp/")
    assert any(t["name"] == "memory_store" for t in guide["mcp"]["tools"])
    assert "llm_quickstart" in guide
    assert "path_a_http_api" in guide["llm_quickstart"]
    assert "path_b_remote_mcp" in guide["llm_quickstart"]
    assert "rows[]" in " ".join(guide["llm_quickstart"]["llm_rules"])
    blob = str(guide).lower()
    for leak in ("mongodb", "atlas", "cloudflare r2", "creds.db", "pip install", "/opt/memory"):
        assert leak not in blob, leak


def test_skill_prompt_includes_mcp_setup(client) -> None:
    prompt = client.get("/api/skill-prompt").json()["prompt"]
    assert "/api/mcp/" in prompt
    assert "memory_store" in prompt
    assert "memory_search" in prompt
    assert "START HERE" in prompt
    assert "Remote HTTP MCP" in prompt or "Path B" in prompt
    assert "mode=semantic" in prompt
    low = prompt.lower()
    for leak in ("mongodb atlas", "cloudflare r2", "creds.db", "pip install -e"):
        assert leak not in low, leak


def test_openapi_and_docs_available(client) -> None:
    r = client.get("/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    assert "paths" in schema
    assert "/api/memories" in schema["paths"]
    assert "/api/guide" in schema["paths"]
    # Swagger UI shell
    docs = client.get("/docs")
    assert docs.status_code == 200


def test_list_memories_empty(web_with_store) -> None:
    client, _ = web_with_store
    r = client.get("/api/memories")
    data = r.json()
    assert data["ok"] is True
    assert data["count"] == 0
    assert data["total"] == 0
    assert data["page"] == 1
    assert data["rows"] == []


def test_list_memories_pagination(web_with_store) -> None:
    client, store = web_with_store
    for i in range(5):
        store.store(content=f"Memory number {i}", title=f"m{i}", type="note")

    r1 = client.get("/api/memories?limit=2&page=1")
    d1 = r1.json()
    assert d1["ok"] is True
    assert d1["count"] == 2
    assert d1["total"] == 5
    assert d1["page"] == 1
    assert d1["page_size"] == 2
    assert d1["total_pages"] == 3
    assert d1["has_prev"] is False
    assert d1["has_next"] is True
    ids1 = {row["id"] for row in d1["rows"]}

    r2 = client.get("/api/memories?limit=2&page=2")
    d2 = r2.json()
    assert d2["count"] == 2
    assert d2["page"] == 2
    assert d2["has_prev"] is True
    assert d2["has_next"] is True
    ids2 = {row["id"] for row in d2["rows"]}
    assert ids1.isdisjoint(ids2)

    r3 = client.get("/api/memories?limit=2&page=3")
    d3 = r3.json()
    assert d3["count"] == 1
    assert d3["page"] == 3
    assert d3["has_next"] is False


def test_store_then_list_and_get_and_delete(web_with_store) -> None:
    client, store = web_with_store
    # Insert a memory directly via the store.
    created = store.store(
        content="Decided on JWT (RS256) for auth.",
        title="Use JWT",
        type="decision",
        tags=["auth", "backend"],
        scope="global",
    )
    mid = created["id"]

    # List reflects it.
    r = client.get("/api/memories")
    data = r.json()
    assert data["count"] == 1
    assert data["rows"][0]["id"] == mid

    # Get returns content.
    r = client.get(f"/api/memories/{mid}")
    data = r.json()
    assert data["ok"] is True
    assert "JWT" in data["memory"]["content"]

    # Delete removes it.
    r = client.delete(f"/api/memories/{mid}")
    assert r.json()["ok"] is True
    assert client.get("/api/memories").json()["count"] == 0


def test_search_with_query(web_with_store) -> None:
    client, store = web_with_store
    store.store(content="Authentication uses JWT tokens.", title="Auth", type="note")
    store.store(content="Database connection pooling notes.", title="DB", type="note")
    r = client.get("/api/memories?q=JWT")
    data = r.json()
    assert data["ok"] is True
    assert data["count"] >= 1
    assert any("JWT" in (row.get("snippet") or "") or "JWT" in (row.get("title") or "")
               for row in data["rows"])


def test_get_missing_memory_returns_error(web_with_store) -> None:
    client, _ = web_with_store
    r = client.get("/api/memories/does-not-exist")
    data = r.json()
    assert data["ok"] is False
    assert "not found" in data["error"].lower()


def test_delete_missing_memory_returns_error(web_with_store) -> None:
    client, _ = web_with_store
    r = client.delete("/api/memories/does-not-exist")
    data = r.json()
    assert data["ok"] is False


def test_list_filters_by_type(web_with_store) -> None:
    client, store = web_with_store
    store.store(content="A note.", title="n1", type="note")
    store.store(content="A decision.", title="d1", type="decision")
    r = client.get("/api/memories?type=decision")
    data = r.json()
    assert data["ok"] is True
    assert all(row["type"] == "decision" for row in data["rows"])


def test_store_memory_endpoint(web_with_store) -> None:
    client, _ = web_with_store
    r = client.post("/api/memories", json={
        "content": "Use JWT for auth.",
        "title": "JWT decision",
        "type": "decision",
        "scope": "global",
        "tags": ["auth", "backend"],
    })
    data = r.json()
    assert data["ok"] is True
    mid = data["memory"]["id"]
    assert mid

    listed = client.get("/api/memories").json()
    assert listed["count"] == 1
    assert listed["rows"][0]["id"] == mid


def test_store_memory_requires_content(web_with_store) -> None:
    client, _ = web_with_store
    r = client.post("/api/memories", json={"content": "", "type": "note"})
    data = r.json()
    assert data["ok"] is False
    assert "content" in data["error"].lower()


def test_store_memory_with_explicit_id_roundtrips(web_with_store) -> None:
    """An explicit memory_id stores, and can be re-stored after delete (undo)."""
    client, _ = web_with_store
    body = {"content": "undo me", "title": "t", "type": "note", "memory_id": "undo_1"}
    r = client.post("/api/memories", json=body)
    assert r.json()["ok"] is True
    assert r.json()["memory"]["id"] == "undo_1"

    # Delete, then restore with the same id (delete-undo path).
    assert client.delete("/api/memories/undo_1").json()["ok"] is True
    r2 = client.post("/api/memories", json=body)
    assert r2.json()["ok"] is True
    assert r2.json()["memory"]["id"] == "undo_1"
    assert "undo me" in client.get("/api/memories/undo_1").json()["memory"]["content"]


def test_stats_endpoint(web_with_store) -> None:
    client, store = web_with_store
    store.store(content="note one.", title="n1", type="note", scope="global")
    store.store(content="note two.", title="n2", type="note", scope="project")
    store.store(content="a decision.", title="d1", type="decision", scope="global")

    r = client.get("/api/stats")
    data = r.json()
    assert data["ok"] is True
    stats = data["stats"]
    assert stats["total"] == 3
    assert stats["active"] == 3
    assert stats["archived"] == 0
    assert stats["by_type"]["note"] == 2
    assert stats["by_type"]["decision"] == 1
    assert "by_agent" in stats
    assert len(stats["created_by_day"]) == 30


def test_list_returns_clean_error_when_backend_down(monkeypatch) -> None:
    """Regression: the `type` query param must not shadow the builtin type()
    in the except handler — an unreachable backend must return a clean error
    envelope, not crash with a 500 / TypeError."""
    import os
    import tempfile
    tmp = tempfile.mkdtemp()
    monkeypatch.setenv("MEMORY_CONFIG_DIR", tmp)
    # Write a complete-but-bogus config so the store is constructed and then
    # fails when it tries to reach the (nonexistent) Mongo.
    cfg_path = os.path.join(tmp, "config.toml")
    with open(cfg_path, "w") as f:
        f.write(
            'mongodb_uri = "mongodb://nonexistent-host-xyz:27017"\n'
            'r2_account_id = "a"\nr2_access_key_id = "k"\n'
            'r2_secret_access_key = "s"\n'
        )
    client = TestClient(app_mod.app)
    # Don't follow into a real 30s Mongo timeout — override the store factory
    # to raise an unexpected (non-Store) exception and confirm the handler
    # returns ok:false rather than 500ing.
    def boom():
        raise RuntimeError("simulated backend explosion")

    monkeypatch.setattr(app_mod, "_store", boom)
    r = client.get("/api/memories")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert "RuntimeError" in data["error"]


# ── Auth ──────────────────────────────────────────────────────────────────
def test_me_reports_auth_disabled(client) -> None:
    r = client.get("/api/me")
    data = r.json()
    assert data["ok"] is True
    assert data["auth_enabled"] is False
    assert data["authenticated"] is True
    assert data["username"] is None
    assert data["workspace_access"] == "all"
    assert set(data["permissions"]) == {"tag:manage", "workspace:manage"}
    assert data["capabilities"]["memory:write"] is True
    assert data["organization_api"] is False
    assert data["organization_ui"] is False


def test_protected_routes_401_when_auth_enabled(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    c = TestClient(app_mod.app)
    assert c.get("/api/config").status_code == 401
    assert c.get("/api/memories").status_code == 401
    # Public routes stay open.
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/me").status_code == 200


def test_login_flow(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    c = TestClient(app_mod.app)

    # Wrong password is rejected.
    r = c.post("/api/login", json={"username": "admin", "password": "nope"})
    assert r.json()["ok"] is False

    # Correct password sets a session cookie.
    r = c.post("/api/login", json={"username": "admin", "password": "secret-pw"})
    assert r.json()["ok"] is True

    # Session cookie now grants access to protected routes.
    me = c.get("/api/me").json()
    assert me["authenticated"] is True
    assert me["kind"] == "admin" and me["role"] == "admin"
    assert me["workspace_access"] == "all"
    assert set(me["permissions"]) == {"workspace:manage", "tag:manage"}
    assert me["capabilities"]["memory:delete"] is True
    assert c.get("/api/config").status_code == 200

    # Logout clears the session.
    c.post("/api/logout")
    assert c.get("/api/config").status_code == 401


def test_login_wrong_password_is_401(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    c = TestClient(app_mod.app)
    r = c.post("/api/login", json={"username": "admin", "password": "wrong"})
    assert r.status_code == 401
    assert r.json()["ok"] is False


def test_login_rate_limited_after_repeated_failures(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    c = TestClient(app_mod.app)
    # Five failures allowed; the sixth is rate-limited (429).
    for _ in range(5):
        assert c.post("/api/login", json={"username": "admin", "password": "bad"}).status_code == 401
    assert c.post("/api/login", json={"username": "admin", "password": "bad"}).status_code == 429
    # Even a correct password is refused while rate-limited.
    assert c.post("/api/login", json={"username": "admin", "password": "secret-pw"}).status_code == 429


def test_login_overlay_visible_in_index_html() -> None:
    """First paint is the public landing; the sign-in dialog starts hidden and
    opens only via the landing CTA (front-porch flow, 2026-11-28)."""
    from memory_mcp.web.app import STATIC_DIR

    html = (STATIC_DIR / "index.html").read_text()
    assert '<div class="login hidden" id="login-screen"' in html
    assert 'id="landing" class="lp hidden"' in html
    assert 'id="landing-signin"' in html


def test_tokens_error_row_escaped_in_app_js() -> None:
    """The Tokens table error path must escape the error string (XSS)."""
    from memory_mcp.web.app import STATIC_DIR

    js = (STATIC_DIR / "app.js").read_text()
    assert 'Could not load tokens. ${escapeHtml(error || "")}' in js
    # Hash routing helpers are present for the Memories-as-main-app pattern.
    assert "function routeFromHash" in js
    assert "function parseHash" in js
    assert "credentials: \"same-origin\"" in js


def test_top_navigation_present() -> None:
    """Top tabs and the More menu cover every section and are wired up."""
    import re

    from memory_mcp.web.app import STATIC_DIR

    html = (STATIC_DIR / "index.html").read_text()
    js = (STATIC_DIR / "app.js").read_text()
    sections = {"dashboard", "memories", "workspaces", "tokens", "audit", "help"}

    nav = re.search(r'<nav class="tabs[^"]*".*?</nav>', html, re.S)
    assert nav is not None
    assert set(re.findall(r'data-tab="([^"]+)"', nav.group(0))) == sections

    # Dashboard and Memories stay in the bar; the rest are also in More.
    # Settings is the header gear, plus More on phones where the gear is hidden.
    more = re.search(r'id="tabs-more-menu".*?</div>', html, re.S)
    assert more is not None
    assert set(re.findall(r'data-tab="([^"]+)"', more.group(0))) == (sections - {
        "dashboard",
        "memories",
    }) | {"configure"}
    gear = re.search(r'<button id="settings-open"[^>]*>', html)
    assert gear is not None and 'data-tab="configure"' in gear.group(0)

    assert 'id="tabs-more"' in html
    assert "#tabs-more-menu" in js
    assert "/static/top-navigation.css" in html


def test_docs_gated_when_auth_enabled(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    c = TestClient(app_mod.app)
    assert c.get("/docs").status_code == 401
    assert c.get("/openapi.json").status_code == 401
    # Public docs opt-out keeps them open.
    monkeypatch.setenv("MEMORY_PUBLIC_DOCS", "1")
    assert c.get("/docs").status_code == 200


def test_docs_reject_bearer_when_auth_enabled(tmp_path, monkeypatch) -> None:
    """OpenAPI includes admin config schemas — Bearer must not open it."""
    from memory_mcp.web import api_tokens

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    monkeypatch.delenv("MEMORY_PUBLIC_DOCS", raising=False)
    # issue a full-scope API token via admin session
    c = TestClient(app_mod.app)
    c.post("/api/login", json={"username": "admin", "password": "secret-pw"})
    created = c.post(
        "/api/tokens",
        json={"name": "agent", "scopes": ["memory:read", "memory:write", "memory:delete"], "memory_access": "all"},
    ).json()
    secret = created["token"]["token"]
    # logout admin cookie
    c.post("/api/logout")
    headers = {"Authorization": f"Bearer {secret}"}
    assert c.get("/openapi.json", headers=headers).status_code == 403
    assert c.get("/docs", headers=headers).status_code == 403
    # guide still works with Bearer
    assert c.get("/api/guide", headers=headers).status_code == 200


def test_request_base_url_ignores_x_forwarded_without_trust_proxy(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "secret-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    monkeypatch.delenv("MEMORY_PUBLIC_BASE_URL", raising=False)
    c = TestClient(app_mod.app)
    c.post("/api/login", json={"username": "admin", "password": "secret-pw"})
    # Spoofed X-Forwarded-* must be ignored without MEMORY_TRUST_PROXY=1.
    r = c.get(
        "/api/guide",
        headers={"x-forwarded-host": "evil.example", "x-forwarded-proto": "http"},
    )
    base = r.json()["guide"]["base_url"] if "guide" in r.json() else r.json().get("base_url", "")
    assert "evil.example" not in base
    assert "testserver" in base or "localhost" in base or "127.0.0.1" in base


def test_patch_and_bulk_delete(web_with_store) -> None:
    client, store = web_with_store
    a = store.store(content="one", title="t1", type="note")
    b = store.store(content="two", title="t2", type="note")
    aid, bid = a["id"], b["id"]
    r = client.patch(f"/api/memories/{aid}", json={"title": "t1-updated", "content": "one+"})
    assert r.json()["ok"] is True
    assert r.json()["memory"]["title"] == "t1-updated"
    r = client.post("/api/memories/bulk-delete", json={"ids": [aid, bid]})
    data = r.json()
    assert data["ok"] is True
    assert set(data["deleted"]) == {aid, bid}
    assert client.get("/api/memories").json()["total"] == 0


def test_download_and_status(web_with_store) -> None:
    client, store = web_with_store
    doc = store.store(content="hello md", title="h", type="note")
    mid = doc["id"]
    r = client.get(f"/api/memories/{mid}/download")
    data = r.json()
    assert data["ok"] is True
    assert "hello md" in data.get("markdown", "")
    r = client.get("/api/status")
    assert r.status_code == 200
    assert "status" in r.json()


def test_status_semantic_coverage_counts(web_with_store) -> None:
    client, store = web_with_store
    model = store._cfg.embedding_model
    a = store.store(content="no vector here", title="a", type="note")
    b = store.store(content="current vector here", title="b", type="note")
    c = store.store(content="stale vector here", title="c", type="note")
    store._coll.update_one(
        {"_id": b["id"]},
        {"$set": {"embedding": [0.1, 0.2], "embedding_model": model}},
    )
    store._coll.update_one(
        {"_id": c["id"]},
        {"$set": {"embedding": [0.3, 0.4], "embedding_model": "old-model"}},
    )
    sem = client.get("/api/status").json()["status"]["semantic"]
    assert sem["total"] == 3
    # With no provider configured, existing vectors are stale.
    assert sem["current"] == 0
    assert sem["missing"] == 1
    assert sem["stale"] == 2
    # conftest config leaves the provider disabled.
    assert sem["configured"] is False
    assert sem["effective_mode"] == "keyword"
    assert sem["model"] == ""


def test_status_semantic_configured_reports_hybrid(
    web_with_store, monkeypatch
) -> None:
    client, store = web_with_store
    store.store(content="one memory", title="one", type="note")
    monkeypatch.setenv("MEMORY_EMBEDDING_PROVIDER", "cloudflare")
    monkeypatch.setenv("CF_API_TOKEN", "test-token")
    monkeypatch.setenv("CF_ACCOUNT_ID", "acct")
    monkeypatch.setattr(
        app_mod, "diagnose_embedding", lambda cfg: {"ok": True, "message": "ok"}
    )
    sem = client.get("/api/status").json()["status"]["semantic"]
    assert sem["configured"] is True
    assert sem["provider_ok"] is True
    assert sem["effective_mode"] == "hybrid"
    assert sem["model"] == store._cfg.embedding_model
    assert sem["total"] == 1
    assert sem["missing"] == 1


def test_status_semantic_provider_failure_falls_back_to_keyword(
    web_with_store, monkeypatch
) -> None:
    client, _ = web_with_store
    monkeypatch.setenv("MEMORY_EMBEDDING_PROVIDER", "cloudflare")
    monkeypatch.setenv("CF_API_TOKEN", "test-token")
    monkeypatch.setenv("CF_ACCOUNT_ID", "acct")
    monkeypatch.setattr(
        app_mod,
        "diagnose_embedding",
        lambda cfg: {"ok": False, "message": "bad token"},
    )
    sem = client.get("/api/status").json()["status"]["semantic"]
    assert sem["configured"] is True
    assert sem["provider_ok"] is False
    assert sem["effective_mode"] == "keyword"
    assert "keyword" in sem["message"]


def test_skill_pack_zip(client) -> None:
    r = client.get("/api/skill-pack.zip")
    assert r.status_code == 200
    assert "zip" in r.headers.get("content-type", "")


# ── Archive / unarchive / purge endpoints ─────────────────────────────────
def test_archive_endpoint_hides_and_restores(web_with_store) -> None:
    client, store = web_with_store
    doc = store.store(content="to archive", title="a", type="note")
    mid = doc["id"]

    r = client.post(f"/api/memories/{mid}/archive")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["memory"]["archived_at"]

    # Default list hides it; archived view shows it.
    assert client.get("/api/memories").json()["total"] == 0
    assert client.get("/api/memories?status=archived").json()["total"] == 1
    assert client.get("/api/memories?status=all").json()["total"] == 1

    r2 = client.post(f"/api/memories/{mid}/unarchive")
    assert r2.json()["ok"] is True
    assert client.get("/api/memories").json()["total"] == 1


def test_bulk_archive_and_purge(web_with_store) -> None:
    client, store = web_with_store
    a = store.store(content="a", type="note")
    b = store.store(content="b", type="note")

    r = client.post("/api/memories/bulk-archive", json={"ids": [a["id"], b["id"]]})
    data = r.json()
    assert data["ok"] is True
    assert data["count"] == 2
    assert client.get("/api/memories").json()["total"] == 0

    p = client.post("/api/memories/purge-archived")
    assert p.json()["purged"] == 2
    assert client.get("/api/memories?status=all").json()["total"] == 0


def test_bulk_unarchive(web_with_store) -> None:
    client, store = web_with_store
    a = store.store(content="a", type="note")
    store.archive(a["id"])
    r = client.post("/api/memories/bulk-unarchive", json={"ids": [a["id"]]})
    assert r.json()["count"] == 1
    assert client.get("/api/memories").json()["total"] == 1


def test_archive_unknown_id_errors(web_with_store) -> None:
    client, _ = web_with_store
    r = client.post("/api/memories/does-not-exist/archive")
    assert r.json()["ok"] is False


def test_ui_has_archive_and_token_login_controls(client) -> None:
    html = client.get("/").text
    assert 'id="mem-status-filter"' in html
    assert 'id="mem-mode"' in html
    assert 'id="mem-dupes-btn"' in html
    assert 'id="dupes-modal"' in html
    assert 'id="chip-embedding"' in html
    js = client.get("/static/app.js").text
    assert 'test.id = "test-embeddings"' in js
    assert 'id="mem-archive"' in html
    assert 'id="mem-history"' in html
    assert 'id="mem-history-modal"' in html
    assert 'id="mem-links"' in html
    assert 'id="mem-graph-pane"' in html
    assert 'id="mem-view-seg"' in html
    assert 'id="dash-chart-activity"' in html
    assert 'id="mem-tags-btn"' in html
    assert 'id="bulk-edit-modal"' in html
    assert 'id="tags-modal"' in html
    assert 'id="tok-access"' in html
    assert 'id="tok-projects"' in html
    assert 'id="tok-edit-projects"' in html
    assert 'id="tok-presets"' in html
    assert 'id="tok-edit-modal"' in html
    assert 'id="users-view-people"' in html
    assert 'id="users-view-tokens"' in html
    assert 'id="arv-people-status"' in html
    assert 'id="users-view-webhooks"' in html
    assert 'id="webhooks-panel"' in html
    assert 'id="login-use-token"' in html
    assert 'id="users-panel"' not in html

    js = client.get("/static/app.js").text
    assert '"archive"' in js and '"unarchive"' in js
    assert "onToggleArchiveMemory" in js
    assert "loadMemoryHistory" in js and "onRestoreVersion" in js
    assert "loadMemoryLinks" in js and "renderGraph" in js
    assert "renderTokenPresets" in js
    assert "onRotateToken" in js and "onSaveEditToken" in js
    assert "loadTagsList" in js and "onApplyBulkEdit" in js
    assert "loadWebhooks" in js
    assert "loadUsers" in js and "onAddUser" in js
    assert "renderRegister" in js and "loadRegister" in js
    assert "onResetUserPassword" in js
    assert "openConfirmModal" in js
    assert "onSignupSubmit" in js
    assert "memory_access" in js
    assert "allowed_projects" in js
    assert "parseNameList" in js
    assert "API_TOKEN_STORAGE_KEY" in js


@pytest.fixture
def authed_web_with_store(store, tmp_path, monkeypatch):
    """Like web_with_store but with admin auth enabled (for token-scoping tests)."""
    s, _fake_r2 = store
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    s._cfg.save()
    monkeypatch.setattr(app_mod, "_store", lambda: s)
    import mongomock  # type: ignore[import-not-found]
    from memory_mcp.web.audit import AuditStore

    a_store = AuditStore(s._cfg, mongo_client=mongomock.MongoClient())
    monkeypatch.setattr(app_mod, "_audit", lambda: a_store)
    return TestClient(app_mod.app), s


def test_organization_management_crud_bootstrap_and_permissions(authed_web_with_store, monkeypatch) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, store = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    assert client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"}).json()["ok"]

    tag = client.post("/api/tags", json={"label": "Planning"})
    assert tag.status_code == 200 and tag.json()["tag"]["slug"] == "planning"
    workspace = client.post("/api/workspaces", json={
        "slug": "Project Alpha", "name": "Project Alpha", "default_tags": ["planning"],
    })
    assert workspace.status_code == 200
    assert client.get("/api/workspaces/project-alpha").json()["workspace"]["default_tags"] == ["planning"]
    assert client.post("/api/workspaces/project-alpha/archive").json()["workspace"]["status"] == "archived"
    assert client.post("/api/workspaces/project-alpha/unarchive").json()["workspace"]["status"] == "active"

    saved = client.post("/api/views", json={
        "name": "Planning view", "visibility": "workspace", "workspace": "project-alpha",
        "filters": {"tags": ["planning"], "tag_match": "all"},
    })
    assert saved.status_code == 200
    assert client.get("/api/views").json()["views"][0]["id"] == saved.json()["view"]["id"]
    assert client.get(f"/api/views/{saved.json()['view']['id']}").json()["view"]["id"] == saved.json()["view"]["id"]
    org = client.get("/api/organization").json()
    assert org["workspaces"][0]["slug"] == "project-alpha"
    assert org["ui_enabled"] is False
    monkeypatch.setenv("MEMORY_ORG_UI", "1")
    assert client.get("/api/organization").json()["ui_enabled"] is True
    me = client.get("/api/me").json()
    assert me["organization_api"] is True and me["organization_ui"] is True
    assert client.get("/api/admin/organization/diagnostics").json()["ok"] is True
    assert client.post("/api/admin/mutations/recover", json={}).json()["ok"] is True
    audit_actions = [row["action"] for row in app_mod._audit().list(limit=100)["rows"]]
    assert "organization.workspace_create" in audit_actions
    assert "organization.mutation_recovery" in audit_actions
    assert client.delete(f"/api/views/{saved.json()['view']['id']}").json()["deleted"] is True

    _rec, token = TokenStore().create(name="reader", scopes=["memory:read"], memory_access="all")
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/workspaces", headers=headers, json={"slug": "nope", "name": "Nope"}).status_code == 403
    assert client.post("/api/tags", headers=headers, json={"label": "Nope"}).status_code == 403
    assert client.get("/api/admin/organization/diagnostics", headers=headers).status_code == 403
    assert client.post("/api/admin/mutations/recover", headers=headers, json={}).status_code == 403
    bad_view = client.post("/api/views", headers=headers, json={"name": "Bad", "filters": {"tags": ["missing"]}})
    assert bad_view.status_code == 400
    _manager, manager_token = TokenStore().create(
        name="workspace-manager", scopes=["memory:read", "workspace:manage"],
        memory_access="all", workspace_access="all",
    )
    manager_headers = {"Authorization": f"Bearer {manager_token}"}
    assert client.post("/api/workspaces", headers=manager_headers, json={"slug": "manager-space", "name": "Managed"}).status_code == 200
    _tag_manager, tag_token = TokenStore().create(
        name="tag-manager", scopes=["memory:read", "tag:manage"], memory_access="all",
    )
    assert client.post("/api/tags", headers={"Authorization": f"Bearer {tag_token}"}, json={"label": "Managed Tag"}).status_code == 200


def test_workspace_removal_retries_partial_failure(authed_web_with_store, monkeypatch) -> None:
    from memory_mcp import organization

    client, store = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    assert client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"}).json()["ok"]
    organization.ensure_organization_indexes(store._db, store._cfg.memory_collection)
    store._db.workspaces.insert_many([
        {"slug": "source", "name": "Source", "status": "active"},
        {"slug": "target", "name": "Target", "status": "active"},
    ])
    memory = store.store(content="retry me", workspace="source")
    original_update = store.update
    attempts = {"count": 0}

    def fail_once(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient mutation failure")
        return original_update(*args, **kwargs)

    monkeypatch.setattr(store, "update", fail_once)
    payload = {"action": "reassign", "target": "target", "idempotency_key": "move-retry", "batch_size": 1}
    first = client.post("/api/workspaces/source/remove", json=payload).json()["operation"]
    assert first["has_more"] is True and first["errors"][0]["id"] == memory["id"]
    second = client.post("/api/workspaces/source/remove", json=payload).json()["operation"]
    assert second["state"] == "complete" and second["errors"] == []
    assert store.get(memory["id"])["workspace_slug"] == "target"


def test_tag_registry_merge_reconciles_memory_and_saved_view_references(authed_web_with_store, monkeypatch) -> None:
    from memory_mcp import organization

    client, store = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    assert client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"}).json()["ok"]
    organization.ensure_organization_indexes(store._db, store._cfg.memory_collection)
    source = client.post("/api/tags", json={"label": "Source Tag"}).json()["tag"]
    target = client.post("/api/tags", json={"label": "Target Tag"}).json()["tag"]
    memory = store.store(content="tagged one", tags=[source["slug"]])
    second_memory = store.store(content="tagged two", tags=[source["slug"]])
    view = client.post("/api/views", json={"name": "Tagged", "filters": {"tags": [source["slug"]]}}).json()["view"]

    original_update = store.update
    attempts = {"count": 0}

    def fail_once(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient tag mutation failure")
        return original_update(*args, **kwargs)

    monkeypatch.setattr(store, "update", fail_once)
    payload = {"action": "merge", "source": source["slug"], "target": target["slug"],
               "idempotency_key": "merge-source-tag", "batch_size": 1}
    first = client.post("/api/tags/remove", json=payload)
    assert first.status_code == 200 and first.json()["has_more"] is True
    second = client.post("/api/tags/remove", json=payload)
    assert second.status_code == 200 and second.json()["has_more"] is True
    merged = client.post("/api/tags/remove", json=payload)
    assert merged.status_code == 200 and merged.json()["state"] == "complete"
    assert store.get(memory["id"])["tags"] == [target["slug"]]
    assert store.get(second_memory["id"])["tags"] == [target["slug"]]
    assert client.get(f"/api/views").json()["views"][0]["filters"]["tags"] == [target["slug"]]
    assert store._db.tag_definitions.find_one({"slug": source["slug"]})["status"] == "archived"
    assert store._db.saved_views.find_one({"id": view["id"]})["filters"]["tags"] == [target["slug"]]


def test_workspace_removal_dry_run_is_idempotent_and_resumes_batches(authed_web_with_store, monkeypatch) -> None:
    from memory_mcp import organization

    client, store = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    assert client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"}).json()["ok"]
    organization.ensure_organization_indexes(store._db, store._cfg.memory_collection)
    store._db.workspaces.insert_many([
        {"slug": "source", "name": "Source", "status": "active"},
        {"slug": "target", "name": "Target", "status": "active"},
    ])
    first = store.store(content="one", workspace="source")
    second = store.store(content="two", workspace="source")
    shared_view = client.post("/api/views", json={
        "name": "Source view", "visibility": "workspace", "workspace": "source",
        "filters": {"workspace": "source"},
    }).json()["view"]
    dry = client.post("/api/workspaces/source/remove", json={
        "action": "reassign", "target": "target", "dry_run": True, "idempotency_key": "move-1",
    })
    assert dry.json()["summary"]["memories"] == 2
    assert store._db.workspaces.find_one({"slug": "source"})["status"] == "active"

    payload = {"action": "reassign", "target": "target", "idempotency_key": "move-1", "batch_size": 1}
    page1 = client.post("/api/workspaces/source/remove", json=payload).json()["operation"]
    assert page1["state"] == "running" and page1["has_more"] is True
    page2 = client.post("/api/workspaces/source/remove", json=payload).json()["operation"]
    assert page2["state"] == "complete" and page2["has_more"] is False
    assert store.get(first["id"])["workspace_slug"] == "target"
    assert store.get(second["id"])["workspace_slug"] == "target"
    assert store._db.workspaces.find_one({"slug": "source"})["status"] == "archived"
    moved_view = store._db.saved_views.find_one({"id": shared_view["id"]})
    assert moved_view["workspace_slug"] == "target"
    assert moved_view["filters"]["workspace"] == "target"
    replay = client.post("/api/workspaces/source/remove", json=payload).json()["operation"]
    assert replay["state"] == "complete"


def test_own_token_only_sees_own_memories(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    rec, pt = TokenStore().create(
        name="agent-a", scopes=["memory:read", "memory:write"], memory_access="own"
    )
    s.store(content="admin memo", owner="admin")
    s.store(content="other agent memo", owner="tok_other")
    s.store(content="my memo", owner=rec.id)
    h = {"Authorization": f"Bearer {pt}"}

    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert [r["owner"] for r in rows] == [rec.id]

    # Dashboard stats must be scoped too — no leaking of other memories' counts.
    st = client.get("/api/stats", headers=h).json()["stats"]
    assert st["total"] == 1
    assert st["active"] == 1
    assert st["archived"] == 0
    assert sum(d["n"] for d in st["created_by_day"]) == 1


def test_own_token_purge_only_affects_own(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    rec, pt = TokenStore().create(
        name="agent-a",
        scopes=["memory:read", "memory:write", "memory:delete"],
        memory_access="own",
    )
    mine = s.store(content="mine", owner=rec.id)
    theirs = s.store(content="theirs", owner="tok_other")
    s.archive(mine["id"])
    s.archive(theirs["id"])
    h = {"Authorization": f"Bearer {pt}"}

    r = client.post("/api/memories/purge-archived", headers=h)
    assert r.json()["purged"] == 1
    # The other owner's archived memory must survive.
    assert s.count(status="archived", owner="tok_other") == 1


def test_token_can_read_schema(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, _ = authed_web_with_store
    _rec, pt = TokenStore().create(name="ro", scopes=["memory:read"], memory_access="all")
    r = client.get("/api/schema", headers={"Authorization": f"Bearer {pt}"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["types"]


def test_own_token_forbidden_on_other_memory(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="agent-a",
        scopes=["memory:read", "memory:write", "memory:delete"],
        memory_access="own",
    )
    theirs = s.store(content="theirs", owner="tok_other")
    h = {"Authorization": f"Bearer {pt}"}
    mid = theirs["id"]
    assert client.get(f"/api/memories/{mid}", headers=h).status_code == 403
    assert client.get(f"/api/memories/{mid}/download", headers=h).status_code == 403
    assert (
        client.patch(f"/api/memories/{mid}", headers=h, json={"title": "x"}).status_code
        == 403
    )
    assert client.delete(f"/api/memories/{mid}", headers=h).status_code == 403


def test_tags_api(web_with_store) -> None:
    client, s = web_with_store
    s.store(content="a", tags=["auth", "backend"])
    s.store(content="b", tags=["auth"])
    r = client.get("/api/tags")
    assert r.json()["ok"] is True
    assert {t["tag"]: t["count"] for t in r.json()["tags"]}["auth"] == 2

    rr = client.post("/api/tags/rename", json={"from_tag": "auth", "to_tag": "identity"})
    assert rr.json()["ok"] is True and rr.json()["count"] == 2
    assert {t["tag"] for t in client.get("/api/tags").json()["tags"]} == {"identity", "backend"}

    rd = client.post("/api/tags/delete", json={"tag": "backend"})
    assert rd.json()["count"] == 1


def test_bulk_edit_api(web_with_store) -> None:
    client, s = web_with_store
    a = s.store(content="a", tags=["x"])
    b = s.store(content="b")
    r = client.post(
        "/api/memories/bulk-edit",
        json={"ids": [a["id"], b["id"]], "add_tags": ["n"], "scope": "project"},
    )
    data = r.json()
    assert data["ok"] is True and data["count"] == 2
    assert "n" in s.get(a["id"], include_content=False)["tags"]


def test_bulk_unassign_requires_dual_write_and_clears_workspace(web_with_store, monkeypatch) -> None:
    client, s = web_with_store
    memory = s.store(content="assigned", project="research")
    monkeypatch.delenv("MEMORY_ORG_DUAL_WRITE", raising=False)
    denied = client.post("/api/memories/bulk-edit", json={"ids": [memory["id"]], "unassign_workspace": True})
    assert denied.status_code == 503

    legacy = s.store(content="legacy project", project="legacy")
    legacy_edit = client.post("/api/memories/bulk-edit", json={"ids": [legacy["id"]], "project": "renamed"})
    assert legacy_edit.json()["ok"] is True
    assert s.get(legacy["id"], include_content=False).get("project") == "renamed"

    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    result = client.post("/api/memories/bulk-edit", json={"ids": [memory["id"]], "unassign_workspace": True})
    assert result.json()["ok"] is True and result.json()["updated"] == [memory["id"]]
    updated = s.get(memory["id"], include_content=False)
    assert updated.get("project") is None and updated.get("workspace_slug") is None


def test_history_api(web_with_store) -> None:
    client, s = web_with_store
    a = s.store(content="one", title="t")
    client.patch(f"/api/memories/{a['id']}", json={"content": "two"})

    h = client.get(f"/api/memories/{a['id']}/history").json()
    assert h["ok"] is True and h["versions"]
    v = h["versions"][0]["version"]
    ver = client.get(f"/api/memories/{a['id']}/history/{v}").json()
    assert "one" in ver["version"]["content"]

    r = client.post(f"/api/memories/{a['id']}/restore", json={"version": v})
    assert r.json()["ok"] is True
    assert "one" in client.get(f"/api/memories/{a['id']}").json()["memory"]["content"]


def test_links_api(web_with_store) -> None:
    client, s = web_with_store
    a = s.store(content="a", title="A")
    b = s.store(content="b", title="B")
    r = client.post(f"/api/memories/{a['id']}/link", json={"related_id": b["id"]})
    assert r.json()["ok"] is True
    rel = client.get(f"/api/memories/{a['id']}/related").json()
    assert [x["id"] for x in rel["related"]] == [b["id"]]
    g = client.get("/api/graph").json()
    assert g["ok"] is True
    assert any(e["from"] == a["id"] and e["to"] == b["id"] for e in g["graph"]["edges"])
    u = client.post(f"/api/memories/{a['id']}/unlink", json={"related_id": b["id"]})
    assert u.json()["ok"] is True


def test_schema_includes_embedding_fields(client) -> None:
    data = client.get("/api/schema").json()
    attrs = [f["attr"] for f in data["fields"]]
    for attr in (
        "embedding_provider", "embedding_model", "embedding_dims",
        "cf_account_id", "cf_api_token",
        "telegram_gateway_url", "telegram_gateway_token", "telegram_allow_chat_ids",
        "memory_api_base", "memory_api_token",
        "rate_limit_per_min", "metrics_token",
    ):
        assert attr in attrs


def test_embedding_config_roundtrip(tmp_path, monkeypatch) -> None:
    from memory_mcp.config import Config

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config.load(allow_partial=True)
    assert cfg.embedding_provider == "none"
    assert cfg.is_embedding_configured() is False

    cfg.embedding_provider = "cloudflare"
    cfg.cf_api_token = "cf-token"
    cfg.r2_account_id = "acct"
    cfg.cf_account_id = "aiacct"
    cfg.save()

    cfg2 = Config.load(allow_partial=True)
    assert cfg2.embedding_provider == "cloudflare"
    assert cfg2.cf_api_token == "cf-token"
    assert cfg2.cf_account_id == "aiacct"
    assert cfg2.embedding_account_id == "aiacct"
    assert cfg2.is_embedding_configured() is True


def test_search_mode_param(web_with_store) -> None:
    client, s = web_with_store
    s.store(content="hello world", title="hi")
    for mode in ("keyword", "semantic", "hybrid"):
        r = client.get(f"/api/memories?q=hello&mode={mode}")
        assert r.json()["ok"] is True


def test_config_test_embedding_target(client) -> None:
    d = client.post("/api/test", json={"target": "embedding"}).json()
    assert d["ok"] is True
    res = d["results"]
    assert len(res) == 1 and res[0]["target"] == "embedding"
    assert "disabled" in res[0]["message"].lower()


def test_duplicates_and_merge_api(web_with_store) -> None:
    client, s = web_with_store
    r = client.get("/api/memories/duplicates")
    assert r.json()["ok"] is True and r.json()["groups"] == []

    a = s.store(content="same body", title="a", tags=["x"])
    b = s.store(content="same body", title="b", tags=["y"])
    m = client.post(
        "/api/memories/merge", json={"keep_id": a["id"], "merge_ids": [b["id"]]}
    )
    assert m.json()["ok"] is True and m.json()["count"] == 1
    assert s.get(b["id"], include_content=False).get("archived_at")


def test_read_token_cannot_merge(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="ro", scopes=["memory:read"], memory_access="all"
    )
    a = s.store(content="keep me", title="keep")
    b = s.store(content="merge me", title="drop")
    r = client.post(
        "/api/memories/merge",
        headers={"Authorization": f"Bearer {pt}"},
        json={"keep_id": a["id"], "merge_ids": [b["id"]]},
    )
    assert r.status_code == 403
    assert "memory:write" in r.json()["error"]
    assert s.get(b["id"], include_content=False).get("archived_at") is None


def test_write_token_can_merge(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="rw", scopes=["memory:read", "memory:write"], memory_access="all"
    )
    a = s.store(content="keep me", title="keep")
    b = s.store(content="merge me", title="drop")
    r = client.post(
        "/api/memories/merge",
        headers={"Authorization": f"Bearer {pt}"},
        json={"keep_id": a["id"], "merge_ids": [b["id"]]},
    )
    assert r.status_code == 200
    assert r.json()["ok"] is True and r.json()["count"] == 1
    assert s.get(b["id"], include_content=False).get("archived_at")


def test_unknown_memories_mutation_is_400(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, _s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="rw", scopes=["memory:read", "memory:write"], memory_access="all"
    )
    r = client.post(
        "/api/memories/not-a-route",
        headers={"Authorization": f"Bearer {pt}"},
        json={},
    )
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert "Unknown API route" in r.json()["error"]


def test_list_filters_by_tag_and_project(web_with_store) -> None:
    client, s = web_with_store
    s.store(content="open task", title="t1", type="task", tags=["todo"], project="memory")
    s.store(content="other task", title="t2", type="task", tags=["todo"], project="other")
    s.store(content="done task", title="t3", type="task", tags=["done"], project="memory")
    s.store(content="a note", title="n1", type="note", tags=["todo"], project="memory")
    s.store(content="both labels", title="both", type="note", tags=["todo", "done"], project="elsewhere")

    r = client.get("/api/memories?tag=todo&type=task")
    data = r.json()
    assert data["ok"] is True
    assert data["total"] == 2
    assert all(row["type"] == "task" and "todo" in row["tags"] for row in data["rows"])

    r = client.get("/api/memories?project=memory")
    data = r.json()
    assert data["ok"] is True
    assert data["total"] == 3
    assert all(row["project"] == "memory" for row in data["rows"])

    r = client.get("/api/memories?tag=todo&project=memory&type=task")
    data = r.json()
    assert data["total"] == 1
    assert data["rows"][0]["title"] == "t1"

    r = client.get("/api/memories?tag=todo&q=open")
    data = r.json()
    assert data["ok"] is True
    assert data["total"] == 1
    assert data["rows"][0]["title"] == "t1"

    r = client.get("/api/memories?tag=todo&tag=done&type=task")
    data = r.json()
    assert data["total"] == 3
    all_tags = client.get("/api/memories?tag=todo&tag=done&tag_match=all")
    assert all_tags.json()["total"] == 1
    invalid_match = client.get("/api/memories?tag_match=none")
    assert invalid_match.status_code == 400


def test_list_invalid_filters_are_400(web_with_store) -> None:
    client, _ = web_with_store
    r = client.get("/api/memories?type=nope")
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert "invalid type" in r.json()["error"]

    r = client.get("/api/memories?status=banana")
    assert r.status_code == 400
    assert "invalid status" in r.json()["error"]

    r = client.get("/api/memories?mode=nope")
    assert r.status_code == 400
    assert "invalid mode" in r.json()["error"]

    r = client.get("/api/memories?tag=")
    assert r.status_code == 400
    assert "invalid tag" in r.json()["error"]

    r = client.get("/api/memories?project=")
    assert r.status_code == 400
    assert "invalid project" in r.json()["error"]

    # Valid status/mode still work (empty store).
    assert client.get("/api/memories?status=archived").json()["ok"] is True
    assert client.get("/api/memories?mode=keyword").json()["ok"] is True


def test_openapi_lists_tag_project_and_batch(client) -> None:
    schema = client.get("/openapi.json").json()
    params = {
        p["name"]
        for p in schema["paths"]["/api/memories"]["get"].get("parameters", [])
    }
    assert "tag" in params
    assert "project" in params
    assert "/api/memories/batch" in schema["paths"]
    assert "post" in schema["paths"]["/api/memories/batch"]


def test_batch_get_memories(web_with_store) -> None:
    client, s = web_with_store
    a = s.store(content="alpha", title="a")
    b = s.store(content="beta", title="b")
    r = client.post(
        "/api/memories/batch",
        json={"ids": [a["id"], b["id"], "missing-id"]},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["count"] == 2
    ids = {m["id"] for m in data["memories"]}
    assert ids == {a["id"], b["id"]}
    assert any(e["id"] == "missing-id" and e["error"] == "not found" for e in data["errors"])

    empty = client.post("/api/memories/batch", json={"ids": []})
    assert empty.status_code == 400


def test_read_token_can_batch_not_write(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    a = s.store(content="x", title="x")
    _rec, pt = TokenStore().create(
        name="ro", scopes=["memory:read"], memory_access="all"
    )
    h = {"Authorization": f"Bearer {pt}"}
    r = client.post("/api/memories/batch", headers=h, json={"ids": [a["id"]]})
    assert r.status_code == 200
    assert r.json()["count"] == 1
    r2 = client.post("/api/memories", headers=h, json={"content": "nope"})
    assert r2.status_code == 403


def test_patch_if_match_version(web_with_store) -> None:
    client, s = web_with_store
    a = s.store(content="one", title="cas")
    assert a["version"] == 1
    r = client.patch(
        f"/api/memories/{a['id']}",
        json={"content": "two"},
        headers={"If-Match": "1"},
    )
    assert r.status_code == 200
    assert r.json()["memory"]["version"] == 2
    assert "two" in r.json()["memory"]["content"]

    stale = client.patch(
        f"/api/memories/{a['id']}",
        json={"content": "three", "expected_version": 1},
    )
    assert stale.status_code == 412
    assert stale.json()["ok"] is False
    got = client.get(f"/api/memories/{a['id']}").json()["memory"]
    assert "two" in got["content"]
    assert got["version"] == 2

    # Last-write-wins when no precondition.
    r3 = client.patch(f"/api/memories/{a['id']}", json={"content": "four"})
    assert r3.status_code == 200
    assert r3.json()["memory"]["version"] == 3


def test_patch_if_match_star_is_no_precondition(web_with_store) -> None:
    client, s = web_with_store
    a = s.store(content="one", title="star")
    r = client.patch(
        f"/api/memories/{a['id']}",
        json={"content": "two"},
        headers={"If-Match": "*"},
    )
    assert r.status_code == 200
    assert r.json()["memory"]["version"] == 2


def test_http_metadata_round_trip(web_with_store) -> None:
    client, _s = web_with_store
    r = client.post(
        "/api/memories",
        json={
            "content": "body text",
            "title": "meta",
            "metadata": {"source": "http", "n": 1},
        },
    )
    assert r.status_code == 200
    mem = r.json()["memory"]
    assert mem["metadata"] == {"source": "http", "n": 1}
    mid = mem["id"]
    got = client.get(f"/api/memories/{mid}").json()["memory"]
    assert got["metadata"] == {"source": "http", "n": 1}

    kept = client.patch(f"/api/memories/{mid}", json={"title": "meta2"})
    assert kept.status_code == 200
    assert kept.json()["memory"]["metadata"] == {"source": "http", "n": 1}

    replaced = client.patch(
        f"/api/memories/{mid}", json={"metadata": {"source": "patched"}}
    )
    assert replaced.status_code == 200
    assert replaced.json()["memory"]["metadata"] == {"source": "patched"}

    bad = client.post("/api/memories", json={"content": "x", "metadata": ["nope"]})
    assert bad.status_code == 422


def test_user_workspace_access_enforced_from_live_user_grants(authed_web_with_store, monkeypatch) -> None:
    from memory_mcp.web.users import UserStore

    client, store = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    UserStore().create(
        username="workspace-editor", password="pw", role="editor",
        workspace_access="selected", allowed_workspaces=["alpha"],
    )
    alpha = store.store(content="visible", project="alpha", owner="someone")
    beta = store.store(content="hidden", project="beta", owner="someone")
    login = client.post(
        "/api/login", json={"username": "workspace-editor", "password": "pw"}
    )
    assert login.json()["ok"] is True

    listed = client.get("/api/memories")
    assert [row["id"] for row in listed.json()["rows"]] == [alpha["id"]]
    assert client.get(f"/api/memories/{beta['id']}").status_code == 403
    assert client.get("/api/memories", params={"project": "beta"}).status_code == 403
    me = client.get("/api/me").json()
    assert me["workspace_access"] == "selected"
    assert me["allowed_workspaces"] == ["alpha"]


def test_workspace_alias_http_queries_writes_and_conflicts(authed_web_with_store, monkeypatch) -> None:
    client, store = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    store._db.workspaces.insert_one({"slug": "alpha", "aliases": ["Alpha Project"], "state": "active"})
    assert client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"}).json()["ok"]

    created = client.post(
        "/api/memories", json={"content": "workspace memory", "workspace": "Alpha Project"}
    )
    assert created.status_code == 200
    memory = created.json()["memory"]
    assert memory["project"] == "alpha"
    assert memory["workspace_slug"] == "alpha"
    listed = client.get("/api/memories", params={"workspace": "Alpha Project"})
    assert [row["id"] for row in listed.json()["rows"]] == [memory["id"]]

    conflict = client.get(
        "/api/memories", params={"workspace": "alpha", "project": "beta"}
    )
    assert conflict.status_code == 400
    bad_write = client.post(
        "/api/memories",
        json={"content": "conflicting", "workspace": "alpha", "project": "beta"},
    )
    assert bad_write.status_code == 400


def test_tag_management_scope_is_an_alternative_to_memory_write(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, store = authed_web_with_store
    store.store(content="tagged", tags=["old"])
    _rec, manager_token = TokenStore().create(
        name="tag-manager", scopes=["memory:read", "tag:manage"],
        memory_access="all",
    )
    headers = {"Authorization": f"Bearer {manager_token}"}
    renamed = client.post(
        "/api/tags/rename", headers=headers,
        json={"from_tag": "old", "to_tag": "new"},
    )
    assert renamed.status_code == 200 and renamed.json()["count"] == 1
    assert store.list_tags()[0]["tag"] == "new"

    _reader, reader_token = TokenStore().create(
        name="reader", scopes=["memory:read"], memory_access="all"
    )
    denied = client.post(
        "/api/tags/delete", headers={"Authorization": f"Bearer {reader_token}"},
        json={"tag": "new"},
    )
    assert denied.status_code == 403


def test_workspace_limited_token_is_enforced_at_store_boundary(authed_web_with_store, monkeypatch) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    _rec, plaintext = TokenStore().create(
        name="workspace-limited",
        scopes=["memory:read", "memory:write", "memory:delete"],
        memory_access="all",
        workspace_access="selected",
        allowed_workspaces=["alpha"],
    )
    alpha = s.store(content="visible", project="alpha", owner="another-owner")
    beta = s.store(content="hidden", project="beta", owner="another-owner")
    headers = {"Authorization": f"Bearer {plaintext}"}

    listed = client.get("/api/memories", headers=headers)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["rows"]] == [alpha["id"]]
    assert client.get(f"/api/memories/{beta['id']}", headers=headers).status_code == 403
    assert client.get(
        "/api/memories", headers=headers, params={"project": "beta"}
    ).status_code == 403
    denied_write = client.post(
        "/api/memories", headers=headers,
        json={"content": "not allowed", "project": "beta"},
    )
    assert denied_write.status_code == 403
    assert client.get("/api/stats", headers=headers).json()["stats"]["active"] == 1


def test_project_limited_token(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="proj",
        scopes=["memory:read", "memory:write", "memory:delete"],
        memory_access="all",
        allowed_projects=["memory"],
    )
    inside = s.store(content="in project", project="memory", owner="someone")
    outside = s.store(content="other project", project="other", owner="someone")
    h = {"Authorization": f"Bearer {pt}"}

    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert [row["id"] for row in rows] == [inside["id"]]
    assert client.get(f"/api/memories/{inside['id']}", headers=h).status_code == 200
    assert client.get(f"/api/memories/{outside['id']}", headers=h).status_code == 403
    assert client.get("/api/memories", headers=h, params={"project": "other"}).status_code == 403
    listed = client.get("/api/memories", headers=h, params={"project": "memory"})
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    denied = client.post(
        "/api/memories", headers=h, json={"content": "nope", "project": "other"}
    )
    assert denied.status_code == 403
    missing = client.post("/api/memories", headers=h, json={"content": "no project"})
    assert missing.status_code == 403
    good = client.post(
        "/api/memories", headers=h, json={"content": "yes", "project": "memory"}
    )
    assert good.status_code == 200
    assert good.json()["memory"]["project"] == "memory"

    batch = client.post(
        "/api/memories/batch",
        headers=h,
        json={"ids": [inside["id"], outside["id"]]},
    )
    assert batch.status_code == 200
    body = batch.json()
    assert [m["id"] for m in body["memories"]] == [inside["id"]]
    assert any(e["id"] == outside["id"] and e["error"] == "forbidden" for e in body["errors"])


def test_empty_allowlist_keeps_own_and_all(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    own, own_pt = TokenStore().create(
        name="own-open",
        scopes=["memory:read"],
        memory_access="own",
    )
    s.store(content="mine", project="other", owner=own.id)
    s.store(content="theirs", project="memory", owner="tok_other")
    own_rows = client.get(
        "/api/memories", headers={"Authorization": f"Bearer {own_pt}"}
    ).json()["rows"]
    assert [row["owner"] for row in own_rows] == [own.id]
    assert own_rows[0]["project"] == "other"

    _all, all_pt = TokenStore().create(
        name="all-open",
        scopes=["memory:read", "memory:write"],
        memory_access="all",
    )
    all_headers = {"Authorization": f"Bearer {all_pt}"}
    all_rows = client.get("/api/memories", headers=all_headers).json()["rows"]
    assert {row["project"] for row in all_rows} == {"other", "memory"}
    created = client.post(
        "/api/memories", headers=all_headers, json={"content": "all access"}
    ).json()["memory"]
    assert created["owner"] == _all.id


def test_tag_limited_token_matches_any_tag(authed_web_with_store) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="tagged",
        scopes=["memory:read", "memory:write"],
        memory_access="all",
        allowed_tags=["alpha"],
    )
    yes = s.store(content="has alpha", tags=["alpha", "beta"])
    no = s.store(content="only beta", tags=["beta"])
    h = {"Authorization": f"Bearer {pt}"}
    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert [row["id"] for row in rows] == [yes["id"]]
    assert client.get(f"/api/memories/{no['id']}", headers=h).status_code == 403
    assert client.get("/api/memories", headers=h, params=[("tag", "beta")]).status_code == 403
    bad = client.post(
        "/api/memories", headers=h, json={"content": "no tag", "tags": ["beta"]}
    )
    assert bad.status_code == 403
    good = client.post(
        "/api/memories", headers=h, json={"content": "tagged", "tags": ["alpha"]}
    )
    assert good.status_code == 200





def test_llm_board_pick_tag_fires_dedicated_webhook(web_with_store, monkeypatch) -> None:
    """A note tagged llm-board-pick fires the bridge event with the card draft."""
    client, s = web_with_store
    fired: list = []
    monkeypatch.setattr(
        app_mod, "_fire_webhook", lambda event, payload: fired.append((event, payload))
    )

    r = client.post(
        "/api/memories",
        json={
            "title": "Ship the parser",
            "content": "The parser must handle quoted ids.",
            "tags": ["llm-board-pick", "parser"],
            "project": "llm-board",
        },
    )
    assert r.json()["ok"] is True
    events = [e for e, _ in fired]
    assert "llm-board-pick" in events and "memory.stored" in events
    payload = dict(fired[events.index("llm-board-pick")][1])
    assert payload["title"] == "Ship the parser"
    assert payload["content"] == "The parser must handle quoted ids."
    assert payload["tags"] == ["parser"]  # the trigger tag itself is dropped
    assert payload["project"] == "llm-board"

    # an ordinary note never fires the bridge
    fired.clear()
    client.post("/api/memories", json={"title": "Plain", "content": "no label"})
    assert "llm-board-pick" not in [e for e, _ in fired]


# ── Backup upload bounds ───────────────────────────────────────────────────
def test_import_rejects_oversized_stream(client, monkeypatch) -> None:
    from memory_mcp import backup

    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 10)
    r = client.post("/api/import", content=b"01234567890")
    assert r.status_code == 413


def test_import_rejects_declared_oversize(client, monkeypatch) -> None:
    from memory_mcp import backup

    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 10)
    r = client.post("/api/import", content=b"x", headers={"content-length": "11"})
    assert r.status_code == 413


def test_import_rejects_invalid_zip_with_400(web_with_store) -> None:
    client, _store = web_with_store
    r = client.post("/api/import", content=b"not a zip")
    assert r.status_code == 400
    assert "Import rejected" in r.json()["error"]


def test_memory_scope_allowlist_read_path(authed_web_with_store) -> None:
    """allowed_memory_scopes=["global"] limits reads to global memories."""
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="global-only",
        scopes=["memory:read"],
        memory_access="all",
        allowed_memory_scopes=["global"],
    )
    h = {"Authorization": f"Bearer {pt}"}
    glob = s.store(content="public note", scope="global", owner="tok_x")
    proj = s.store(
        content="project note", scope="project", project="memory", owner="tok_x"
    )

    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert [row["id"] for row in rows] == [glob["id"]]
    assert client.get(f"/api/memories/{glob['id']}", headers=h).status_code == 200
    assert client.get(f"/api/memories/{proj['id']}", headers=h).status_code == 403
    # Asking for a disallowed scope filter is 403; an allowed one works.
    assert client.get(
        "/api/memories", headers=h, params={"scope": "project"}
    ).status_code == 403
    ok = client.get("/api/memories", headers=h, params={"scope": "global"})
    assert ok.status_code == 200
    assert ok.json()["total"] == 1
    # Storing into a disallowed scope is denied as well.
    denied = client.post(
        "/api/memories", headers=h, json={"content": "x", "scope": "project"}
    )
    assert denied.status_code == 403


def test_scope_acl_token_end_to_end(authed_web_with_store) -> None:
    """scope_acl turns the memory scope field into a read boundary."""
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    rec, pt = TokenStore().create(
        name="acl-bot",
        scopes=["memory:read"],
        memory_access="all",
        scope_acl=True,
    )
    h = {"Authorization": f"Bearer {pt}"}
    glob = s.store(content="g", scope="global", owner="tok_other")
    proj = s.store(
        content="project", scope="project", project="alpha", owner="tok_other"
    )
    agent_own = s.store(content="agent mine", scope="agent", agent="acl-bot", owner="tok_other")
    agent_other = s.store(
        content="agent other", scope="agent", agent="someone-else", owner="tok_other"
    )
    user_mine = s.store(content="user mine", scope="user", owner=rec.id)
    user_other = s.store(content="user other", scope="user", owner="tok_other")

    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert {r["id"] for r in rows} == {glob["id"], agent_own["id"], user_mine["id"]}

    expected_status = {
        glob["id"]: 200,
        proj["id"]: 403,  # project scope without an allowlist → fail closed
        agent_own["id"]: 200,
        agent_other["id"]: 403,
        user_mine["id"]: 200,
        user_other["id"]: 403,
    }
    for mid, status in expected_status.items():
        assert client.get(f"/api/memories/{mid}", headers=h).status_code == status, mid

    # Flipping the flag off restores the unrestricted view immediately.
    TokenStore().update(rec.id, scope_acl=False)
    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert len(rows) == 6


def test_scope_acl_with_project_allowlist_end_to_end(authed_web_with_store) -> None:
    """A scope-ACL token with a project allowlist reads allowed project memories."""
    from memory_mcp.web.api_tokens import TokenStore

    client, s = authed_web_with_store
    _rec, pt = TokenStore().create(
        name="acl-proj",
        scopes=["memory:read"],
        memory_access="all",
        allowed_projects=["alpha"],
        scope_acl=True,
    )
    h = {"Authorization": f"Bearer {pt}"}
    glob = s.store(content="g", scope="global", project="alpha", owner="tok_other")
    in_p = s.store(content="in", scope="project", project="alpha", owner="tok_other")
    out_p = s.store(content="out", scope="project", project="beta", owner="tok_other")
    projectless = s.store(content="no project", scope="global", owner="tok_other")

    rows = client.get("/api/memories", headers=h).json()["rows"]
    assert {r["id"] for r in rows} == {glob["id"], in_p["id"]}
    assert client.get(f"/api/memories/{glob['id']}", headers=h).status_code == 200
    assert client.get(f"/api/memories/{in_p['id']}", headers=h).status_code == 200
    assert client.get(f"/api/memories/{out_p['id']}", headers=h).status_code == 403
    # Allowlist semantics still hide projectless docs (pre-ACL behavior).
    assert client.get(f"/api/memories/{projectless['id']}", headers=h).status_code == 403


def test_database_outage_never_exposes_hosts(web_with_store, monkeypatch) -> None:
    """Driver errors list every host; clients get a plain message and a code."""
    from pymongo.errors import ServerSelectionTimeoutError

    client, s = web_with_store
    secret_host = "shard-00-00.secret.example"

    def down(*_args, **_kwargs):
        raise ServerSelectionTimeoutError(f"No primary: <ServerDescription ('{secret_host}', 27017)>")

    monkeypatch.setattr(s, "count", down)
    monkeypatch.setattr(s, "stats", down)
    for path in ("/api/memories", "/api/stats"):
        response = client.get(path)
        assert secret_host not in response.text
        body = response.json()
        assert body["ok"] is False
        assert body["code"] == "store_unreachable"
        assert body["detail"] == "ServerSelectionTimeoutError"

    # Routes that don't catch it themselves answer 503 rather than crash.
    monkeypatch.setattr(s, "_workspace_filter", down)
    response = client.get("/api/today")
    assert response.status_code == 503
    assert secret_host not in response.text
