"""Phase 5: metrics, rate limit, PWA, mirror, notes import, telegram capture."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from memory_mcp import metrics, notes_import, rate_limit, telegram_capture
from memory_mcp.web import app as app_mod

fastapi = pytest.importorskip("fastapi")


@pytest.fixture(autouse=True)
def _reset_limiters():
    metrics.reset_for_tests()
    rate_limit.reset_for_tests()
    yield
    metrics.reset_for_tests()
    rate_limit.reset_for_tests()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MEMORY_RATE_LIMIT_PER_MIN", raising=False)
    return TestClient(app_mod.app)


def test_metrics_prometheus_after_health(client):
    assert client.get("/api/health").status_code == 200
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "memory_http_requests_total" in r.text
    assert "text/plain" in r.headers.get("content-type", "")


def test_api_metrics_json(client):
    client.get("/api/health")
    r = client.get("/api/metrics")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["requests_total"] >= 1


def test_limiter_returns_503_when_shared_store_is_unavailable(client, monkeypatch):
    from memory_mcp.mongo_db import StoreUnavailable

    monkeypatch.setattr(
        app_mod, "rate_limit_check",
        lambda _request: (_ for _ in ()).throw(StoreUnavailable("unavailable")),
    )
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["code"] == "mongo_unavailable"


def test_health_not_rate_limited(client, monkeypatch):
    monkeypatch.setenv("MEMORY_RATE_LIMIT_PER_MIN", "1")
    rate_limit.reset_for_tests()
    for _ in range(5):
        assert client.get("/api/health").status_code == 200


def test_rate_limit_returns_429(client, monkeypatch):
    monkeypatch.setenv("MEMORY_RATE_LIMIT_PER_MIN", "2")
    rate_limit.reset_for_tests()
    codes = [client.get("/api/schema").status_code for _ in range(4)]
    assert 429 in codes
    limited = client.get("/api/schema")
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers


def test_pwa_manifest_and_sw(client):
    html = client.get("/").text
    assert 'rel="manifest"' in html
    assert "/manifest.webmanifest" in html
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("service-worker-allowed") == "/"
    man = client.get("/manifest.webmanifest")
    assert man.status_code == 200
    assert man.json()["display"] == "standalone"


def test_parse_bookmarks_html():
    html = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<H1>Bookmarks</H1>
<DL><p>
<DT><A HREF="https://example.com">Example</A>
<DT><A HREF="https://github.com">GitHub</A>
</DL><p>
"""
    recs = notes_import.parse_bookmarks_html(html)
    assert len(recs) == 2
    assert recs[0]["url"] == "https://example.com"
    assert recs[0]["title"] == "Example"


def test_import_notes_bookmarks(store, tmp_path):
    s, _ = store
    p = tmp_path / "bookmarks.html"
    p.write_text(
        '<DT><A HREF="https://example.com/a">Alpha</A>\n'
        '<DT><A HREF="https://example.com/b">Beta</A>\n',
        encoding="utf-8",
    )
    res = notes_import.import_notes(s, p)
    assert res["count"] == 2
    rows = s.search("Alpha", mode="keyword")
    assert any("Alpha" in (r.get("title") or "") for r in rows)


def test_import_notes_obsidian_md(store, tmp_path):
    s, _ = store
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text(
        "---\ntitle: Vault note\ntype: fact\ntags: [obsidian]\n---\n\nHello vault\n",
        encoding="utf-8",
    )
    res = notes_import.import_notes(s, vault)
    assert res["count"] == 1
    got = s.get(res["imported"][0])
    assert got["title"] == "Vault note"
    assert "Hello vault" in got["content"]


def test_mirror_roundtrip(store, tmp_path):
    from memory_mcp.mirror import export_dir, import_dir
    from memory_mcp.store import MemoryStore
    import mongomock

    s, _ = store
    doc = s.store(content="mirror body", title="Mirror me", type="note",
                  pinned=True, importance="important", expires_at="2099-01-01T00:00:00Z")
    dest = tmp_path / "mirror"
    out = export_dir(s, dest)
    assert out["count"] >= 1
    assert (dest / "memories" / f"{doc['id']}.md").exists()

    from memory_mcp.config import Config

    cfg = s._cfg  # noqa: SLF001
    s2 = MemoryStore(cfg, mongo_client=mongomock.MongoClient())
    # Reuse same fake R2 by swapping? import reads markdown from disk, store writes new R2.
    # Patch R2 on s2 via monkey — MemoryStore constructs R2Client. Use same store's r2.
    s2._r2 = s._r2  # noqa: SLF001
    res = import_dir(s2, dest)
    assert res["count"] >= 1
    got = s2.get(doc["id"])
    assert got["title"] == "Mirror me"
    assert got["pinned"] and got["importance"] == "important"
    assert got["expires_at"].startswith("2099")


def test_phase5_config_roundtrip(tmp_path, monkeypatch):
    from memory_mcp.config import Config, CredentialStore

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    for key in (
        "TELEGRAM_GATEWAY_URL",
        "TELEGRAM_GATEWAY_API_TOKEN",
        "TELEGRAM_ALLOW_CHAT_IDS",
        "MEMORY_API_BASE",
        "MEMORY_API_TOKEN",
        "MEMORY_RATE_LIMIT_PER_MIN",
        "MEMORY_METRICS_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    cfg = Config.load(allow_partial=True)
    cfg.telegram_gateway_url = "https://tg.dev4help.in"
    cfg.telegram_gateway_token = "tgw_secret"
    cfg.telegram_allow_chat_ids = "42,99"
    cfg.memory_api_base = "https://llmcontext.duckdns.org"
    cfg.memory_api_token = "mem_tok_secret"
    cfg.rate_limit_per_min = 60
    cfg.metrics_token = "scrape-secret"
    cfg.save()

    cfg2 = Config.load(allow_partial=True)
    assert cfg2.telegram_allow_chat_ids == "42,99"
    assert cfg2.rate_limit_per_min == 60
    assert cfg2.memory_api_token == "mem_tok_secret"
    creds = CredentialStore().read_all()
    assert creds.get("memory_api_token") == "mem_tok_secret"
    assert creds.get("telegram_gateway_token") == "tgw_secret"


def test_telegram_remember_and_ignore_chat():
    stored = []
    sent = []

    class FakeMem:
        def store(self, content, title=None):
            stored.append(content)
            return {"id": "abc123"}

        def search(self, query):
            return []

    def send(chat_id, text):
        sent.append((chat_id, text))

    update = {"message": {"chat": {"id": 42}, "text": "/remember hello world"}}
    action = telegram_capture.handle_update(
        update, memory=FakeMem(), send=send, allow=["42"]
    )
    assert action == "stored"
    assert stored == ["hello world"]
    assert sent[0][1].startswith("saved ")

    ignored = telegram_capture.handle_update(
        {"message": {"chat": {"id": 99}, "text": "/remember nope"}},
        memory=FakeMem(),
        send=send,
        allow=["42"],
    )
    assert ignored == "ignore-chat"
