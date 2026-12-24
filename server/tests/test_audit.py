# ruff: noqa: EXE002
"""Tests for the user-wise audit trail (web/audit.py + /api/audit)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

fastapi = pytest.importorskip("fastapi")
import mongomock  # type: ignore[import-not-found]  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from memory_mcp.config import Config  # noqa: E402
from memory_mcp.web import app as app_mod  # noqa: E402
from memory_mcp.web import audit as audit_mod  # noqa: E402


def _cfg() -> Config:
    return Config(
        mongodb_uri="mongodb://test/example",
        mongodb_db="test_memory",
        memory_collection="memories",
        r2_account_id="acct",
        r2_access_key_id="key",
        r2_secret_access_key="secret",
        r2_bucket="test-bucket",
    )


def _event(**kw) -> audit_mod.AuditEvent:
    base = dict(
        actor_kind="admin",
        actor_name="admin",
        action="memory.store",
        resource_type="memory",
        resource_id="abc",
    )
    base.update(kw)
    return audit_mod.AuditEvent(**base)


@pytest.fixture
def astore():
    client = mongomock.MongoClient()
    store = audit_mod.AuditStore(_cfg(), mongo_client=client)
    assert store.ensure_indexes() is True
    return store


# ── AuditStore unit tests ─────────────────────────────────────────────────
def test_record_and_list(astore) -> None:
    assert astore.record(
        _event(
            action="memory.store",
            resource_id="mem1",
            details={"type": "note", "title": "hello"},
        )
    ) is True
    data = astore.list()
    assert data["total"] == 1
    row = data["rows"][0]
    assert row["action"] == "memory.store"
    assert row["actor_name"] == "admin"
    assert row["resource_id"] == "mem1"
    assert row["details"]["type"] == "note"
    assert row["ts"]
    # UTC with Z so browsers don't treat naive ISO as local time.
    assert row["ts"].endswith("Z") or row["ts"].endswith("+00:00")


def test_ts_iso_treats_naive_as_utc() -> None:
    naive = datetime(2026, 8, 16, 12, 0, 0)
    out = audit_mod._ts_iso(naive)
    assert out == "2026-08-16T12:00:00Z"
    aware = datetime(2026, 8, 16, 12, 0, 0, tzinfo=timezone.utc)
    assert audit_mod._ts_iso(aware) == "2026-08-16T12:00:00Z"
    assert audit_mod._ts_iso(None) is None


def test_list_filter_by_actor(astore) -> None:
    astore.record(_event(actor_name="admin", action="auth.login"))
    astore.record(_event(actor_name="claude", action="memory.store"))
    astore.record(_event(actor_name="claude", action="memory.store"))
    data = astore.list(actor_name="claude")
    assert data["total"] == 2
    assert all(r["actor_name"] == "claude" for r in data["rows"])


def test_list_filter_by_action_and_since(astore) -> None:
    old = datetime.now(timezone.utc) - timedelta(days=40)
    astore.record(_event(action="memory.store", resource_id="old", ts=old))
    astore.record(_event(action="memory.store", resource_id="new"))
    astore.record(_event(action="memory.delete", resource_id="del"))

    since = datetime.now(timezone.utc) - timedelta(days=30)
    data = astore.list(action="memory.store", since=since)
    assert data["total"] == 1
    assert data["rows"][0]["resource_id"] == "new"


def test_ensure_indexes_creates_ttl_index(astore) -> None:
    info = astore._coll.index_information()
    assert "ttl_ts" in info
    assert info["ttl_ts"].get("expireAfterSeconds") == audit_mod.AUDIT_TTL_SECONDS
    for name in ("actor_ts", "action_ts", "resource"):
        assert name in info


def test_actors_summary(astore) -> None:
    astore.record(_event(actor_name="admin", action="auth.login"))
    astore.record(_event(actor_name="claude", action="memory.store"))
    astore.record(_event(actor_name="claude", action="memory.store"))
    rows = astore.actors_summary()
    by_name = {r["actor_name"]: r for r in rows}
    assert by_name["claude"]["count"] == 2
    assert by_name["admin"]["count"] == 1
    assert rows[0]["actor_name"] == "claude"  # highest count first
    assert rows[0]["last_ts"]


def test_record_best_effort_when_mongo_missing() -> None:
    store = audit_mod.AuditStore(Config())
    assert store.record(_event(action="auth.login")) is False
    with pytest.raises(audit_mod.AuditUnavailable):
        store.list()
    with pytest.raises(audit_mod.AuditUnavailable):
        store.actors_summary()


def test_record_failure_swallowed() -> None:
    class Boom:
        def __getitem__(self, _):
            raise RuntimeError("mongo down")

    store = audit_mod.AuditStore(_cfg(), mongo_client=Boom())
    assert store.record(_event(action="memory.store")) is False


def test_from_request_uses_resolved_identity() -> None:
    from types import SimpleNamespace

    from memory_mcp.web.api_tokens import AuthIdentity

    ident = AuthIdentity(kind="token", name="claude", scopes=[], token_id="tok_x")
    state = SimpleNamespace(auth=ident)
    request = SimpleNamespace(
        state=state,
        headers={"user-agent": "curl/8.0"},
        client=SimpleNamespace(host="1.2.3.4"),
    )
    ev = audit_mod.from_request(request, action="memory.delete", resource_id="m1")
    assert ev.actor_kind == "token"
    assert ev.actor_name == "claude"
    assert ev.token_id == "tok_x"
    assert ev.ip == "1.2.3.4"
    assert ev.user_agent == "curl/8.0"


# ── API-level tests ───────────────────────────────────────────────────────
@pytest.fixture
def authed_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    return tmp_path


def test_audit_requires_admin_cookie(authed_tmp) -> None:
    client = TestClient(app_mod.app)
    r = client.post(
        "/api/login", json={"username": "admin", "password": "test-admin-pw"}
    )
    assert r.json()["ok"] is True
    assert client.get("/api/audit").status_code == 200
    assert client.get("/api/audit/actors").status_code == 200

    created = client.post("/api/tokens", json={"name": "sup", "preset": "admin"})
    assert created.json()["ok"] is True
    pt = created.json()["token"]["token"]
    # Bearer with the admin scope still cannot read audit.
    assert client.get("/api/audit", headers={"Authorization": f"Bearer {pt}"}).status_code == 403
    assert client.get(
        "/api/audit/actors", headers={"Authorization": f"Bearer {pt}"}
    ).status_code == 403
    # Unauthenticated → 401.
    anon = TestClient(app_mod.app)
    assert anon.get("/api/audit").status_code == 401


def test_required_scope_audit_admin_only() -> None:
    from memory_mcp.web import auth as auth_mod

    assert auth_mod.required_scope("GET", "/api/audit") == "__admin_cookie__"
    assert auth_mod.required_scope("GET", "/api/audit/actors") == "__admin_cookie__"


@pytest.fixture
def audit_web(store, tmp_path, monkeypatch):
    """Open-mode client with memory + audit stores wired to in-memory Mongo."""
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    s, fake_r2 = store
    s._cfg.save()
    monkeypatch.setattr(app_mod, "_store", lambda: s)
    a_store = audit_mod.AuditStore(s._cfg, mongo_client=mongomock.MongoClient())
    monkeypatch.setattr(app_mod, "_audit", lambda: a_store)
    return TestClient(app_mod.app), s, a_store


def test_mutations_appear_in_audit(audit_web) -> None:
    client, _s, a_store = audit_web
    r = client.post("/api/memories", json={"content": "hello", "title": "t", "type": "note"})
    assert r.json()["ok"] is True
    mid = r.json()["memory"]["id"]
    assert client.patch(f"/api/memories/{mid}", json={"title": "t2"}).json()["ok"] is True
    assert client.delete(f"/api/memories/{mid}").json()["ok"] is True

    actions = [row["action"] for row in a_store.list()["rows"]]
    assert "memory.store" in actions
    assert "memory.update" in actions
    assert "memory.delete" in actions
    # Open-mode actor is the synthetic admin "local".
    data = a_store.list(actor_name="local")
    assert data["total"] == 3


def test_audit_endpoint_lists_events(audit_web) -> None:
    client, _s, _a = audit_web
    client.post("/api/memories", json={"content": "boom", "title": "b"})
    r = client.get("/api/audit")
    data = r.json()
    assert data["ok"] is True
    assert data["enabled"] is True
    assert data["total"] >= 1
    assert any(row["action"] == "memory.store" for row in data["rows"])
    # Filter by user via query param.
    r2 = client.get("/api/audit?user=local")
    assert r2.json()["total"] >= 1
    assert all(row["actor_name"] == "local" for row in r2.json()["rows"])


def test_audit_unavailable_returns_empty(audit_web, monkeypatch) -> None:
    client, _s, _a = audit_web
    store = audit_mod.AuditStore(Config(), mongo_client=None)  # not configured
    monkeypatch.setattr(app_mod, "_audit", lambda: store)
    r = client.get("/api/audit")
    data = r.json()
    assert data["ok"] is True
    assert data["enabled"] is False
    assert data["rows"] == []


def test_audit_failure_does_not_break_mutations(audit_web, monkeypatch) -> None:
    client, _s, _a = audit_web

    def boom():
        raise RuntimeError("audit backend down")

    monkeypatch.setattr(app_mod, "_audit", boom)
    r = client.post("/api/memories", json={"content": "still works"})
    assert r.json()["ok"] is True


@pytest.fixture
def auth_audit_web(store, monkeypatch, tmp_path):
    """Auth-enabled client with wired memory + audit stores."""
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    s, fake_r2 = store
    s._cfg.save()
    monkeypatch.setattr(app_mod, "_store", lambda: s)
    a_store = audit_mod.AuditStore(s._cfg, mongo_client=mongomock.MongoClient())
    monkeypatch.setattr(app_mod, "_audit", lambda: a_store)
    c = TestClient(app_mod.app)
    assert c.post("/api/login", json={"username": "admin", "password": "pw"}).json()["ok"] is True
    return c, s, a_store


def test_login_events_recorded(auth_audit_web) -> None:
    c, _s, a_store = auth_audit_web
    c.post("/api/login", json={"username": "admin", "password": "wrong"})
    actions = [row["action"] for row in a_store.list()["rows"]]
    assert "auth.login" in actions
    assert "auth.login_failed" in actions
    fails = [row for row in a_store.list()["rows"] if row["action"] == "auth.login_failed"]
    assert fails[-1]["details"]["username"] == "admin"
    assert "password" not in str(fails[-1])


def test_audit_redacts_token_secret(auth_audit_web) -> None:
    c, _s, a_store = auth_audit_web
    r = c.post("/api/tokens", json={"name": "bot", "preset": "read_write"})
    assert r.json()["ok"] is True
    pt = r.json()["token"]["token"]
    assert pt.startswith("mem_")

    created = [row for row in a_store.list()["rows"] if row["action"] == "token.create"]
    assert created
    ev = created[-1]
    assert ev["details"]["name"] == "bot"
    assert "token" not in ev["details"]
    assert pt not in ev["details"].values()
    assert pt not in ev["user_agent"] if ev["user_agent"] else True

def test_audit_filters_by_category_and_outcome(audit_web) -> None:
    client, _s, a_store = audit_web
    for action, outcome in (
        ("auth.login", "success"), ("auth.login_failed", "failure"),
        ("oauth.authorize", "failure"), ("memory.store", "success"),
        # Must match whole prefixes only: "authority" is not a sign-in.
        ("authority.change", "success"),
    ):
        a_store.record(audit_mod.AuditEvent(
            action=action, actor_name="x", actor_kind="admin", outcome=outcome))

    def actions(query: str) -> set:
        body = client.get(f"/api/audit?{query}").json()
        assert body["total"] == len(body["rows"])
        return {row["action"] for row in body["rows"]}

    assert actions("category=signins") == {"auth.login", "auth.login_failed", "oauth.authorize"}
    assert actions("category=signins&outcome=failure") == {"auth.login_failed", "oauth.authorize"}
    assert actions("outcome=failure&category=memories") == set()
    # An exact action wins over a category.
    assert actions("action=memory.store&category=signins") == {"memory.store"}
    assert client.get("/api/audit?category=nope").status_code == 422
