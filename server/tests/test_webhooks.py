"""Managed webhooks: store CRUD, fan-out delivery, and admin API."""

from __future__ import annotations

import json

import pytest

from memory_mcp import webhooks
from memory_mcp.webhooks import WebhookStore


@pytest.fixture
def wh_store(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MEMORY_WEBHOOK_URL", raising=False)
    return WebhookStore()


def test_webhook_store_crud(wh_store):
    hook = wh_store.add("https://example.com/hook", events=["memory.stored"])
    assert hook["id"] and hook["enabled"] is True
    assert hook["events"] == ["memory.stored"]

    listed = wh_store.list()
    assert [h["id"] for h in listed] == [hook["id"]]

    updated = wh_store.update(hook["id"], enabled=False, events=[])
    assert updated["enabled"] is False
    assert updated["events"] == []  # empty list = all events

    assert wh_store.delete(hook["id"]) is True
    assert wh_store.get(hook["id"]) is None
    assert wh_store.delete(hook["id"]) is False


def test_webhook_store_validates(wh_store):
    with pytest.raises(ValueError):
        wh_store.add("ftp://nope")
    with pytest.raises(ValueError):
        wh_store.add("https://ok.example", events=["memory.nope"])


def test_targets_for_filters(wh_store, monkeypatch):
    monkeypatch.setenv("MEMORY_WEBHOOK_URL", "https://env.example/hook")
    a = wh_store.add("https://a.example", events=["memory.stored"])
    b = wh_store.add("https://b.example")  # all events
    wh_store.add("https://c.example", enabled=False)

    ids = [t["id"] for t in webhooks.targets_for("memory.stored")]
    assert ids == ["env", a["id"], b["id"]]

    ids = [t["id"] for t in webhooks.targets_for("memory.deleted")]
    assert ids == ["env", b["id"]]


def test_fire_fans_out_and_logs(wh_store, monkeypatch):
    seen = []

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=None):
        seen.append(
            {"url": req.full_url, "body": json.loads(req.data.decode("utf-8"))}
        )
        return FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setenv("MEMORY_WEBHOOK_URL", "https://env.example/hook")
    wh_store.add("https://a.example", events=["memory.stored"])
    wh_store.add("https://b.example")

    results = webhooks.fire("memory.stored", {"id": "abc"})
    assert [r["ok"] for r in results] == [True, True, True]
    assert {s["url"] for s in seen} == {
        "https://env.example/hook",
        "https://a.example",
        "https://b.example",
    }
    assert all(s["body"] == {"event": "memory.stored", "payload": {"id": "abc"}} for s in seen)
    log = webhooks.recent(10)
    assert {e.get("webhook_id") for e in log} >= {"env"}

    # a only wants memory.stored → filtered out for other events.
    seen.clear()
    webhooks.fire("memory.deleted", {"id": "abc"})
    assert {s["url"] for s in seen} == {"https://env.example/hook", "https://b.example"}


def test_fire_records_skip_when_no_targets(wh_store):
    results = webhooks.fire("memory.stored", {})
    assert len(results) == 1
    assert results[0]["skipped"] is True


# ── Admin HTTP API ────────────────────────────────────────────────────────
@pytest.fixture
def admin_client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    monkeypatch.delenv("MEMORY_WEBHOOK_URL", raising=False)
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod

    client = TestClient(app_mod.app)
    assert client.post(
        "/api/login", json={"username": "admin", "password": "test-admin-pw"}
    ).json()["ok"]
    return client


def test_webhook_api_requires_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod

    client = TestClient(app_mod.app)  # not logged in
    r = client.post("/api/webhooks", json={"url": "https://x.example"})
    assert r.status_code in (401, 403)


def test_webhook_api_crud_roundtrip(admin_client):
    r = admin_client.post(
        "/api/webhooks",
        json={"url": "https://hooks.example/mem", "events": ["memory.stored"]},
    )
    assert r.status_code == 200 and r.json()["ok"]
    wid = r.json()["webhook"]["id"]

    listed = admin_client.get("/api/webhooks").json()
    assert [h["id"] for h in listed["managed"]] == [wid]
    assert "memory.stored" in listed["events"]

    bad = admin_client.post("/api/webhooks", json={"url": "notaurl"})
    assert bad.status_code == 400

    r = admin_client.patch(f"/api/webhooks/{wid}", json={"enabled": False})
    assert r.json()["webhook"]["enabled"] is False

    r = admin_client.post(f"/api/webhooks/{wid}/test")
    assert r.status_code == 200
    assert r.json()["deliveries"][0]["url"] == "https://hooks.example/mem"

    r = admin_client.delete(f"/api/webhooks/{wid}")
    assert r.json()["ok"] is True
    assert admin_client.get("/api/webhooks").json()["managed"] == []
