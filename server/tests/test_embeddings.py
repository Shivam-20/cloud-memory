"""Tests for embeddings + semantic/hybrid search (with a fake embedder)."""

from __future__ import annotations

from memory_mcp.embeddings import cosine


class FakeEmbedder:
    """Tiny deterministic embedder keyed on three words (3-dim)."""

    def embed(self, texts):
        return [self._vec(t) for t in texts]

    def embed_one(self, text):
        return self._vec(text)

    @staticmethod
    def _vec(text):
        t = (text or "").lower()
        return [float(t.count("jwt")), float(t.count("database")), float(t.count("python"))]


def test_cosine():
    assert cosine([1, 0], [1, 0]) == 1.0
    assert cosine([1, 0], [0, 1]) == 0.0
    assert cosine([], [1]) == 0.0
    assert cosine([0, 0], [1, 1]) == 0.0


def test_embed_truncates_huge_content(store):
    s, _ = store
    seen = []

    class Capture(FakeEmbedder):
        def embed_one(self, text):
            seen.append(text)
            return super().embed_one(text)

    s._embedder = Capture()
    from memory_mcp.store import _EMBED_MAX_CHARS

    s.store(content="JWT " + ("x" * (_EMBED_MAX_CHARS + 5000)), title="big")
    assert seen and len(seen[0]) == _EMBED_MAX_CHARS


def test_embed_written_on_store(store):
    s, _ = store
    s._embedder = FakeEmbedder()
    a = s.store(content="JWT auth decision", title="auth")
    doc = s._coll.find_one({"_id": a["id"]})
    assert doc["embedding"] == [1.0, 0.0, 0.0]
    assert doc["embedding_model"] == s._cfg.embedding_model


def test_semantic_search_ranks(store):
    s, _ = store
    s._embedder = FakeEmbedder()
    a = s.store(content="JWT auth decision", title="auth")
    s.store(content="postgres database choice", title="db")
    res = s.search("jwt", mode="semantic")
    assert res and res[0]["id"] == a["id"]


def test_hybrid_and_keyword_modes(store):
    s, _ = store
    s._embedder = FakeEmbedder()
    a = s.store(content="JWT auth decision", title="auth")
    s.store(content="postgres database choice", title="db")
    assert any(r["id"] == a["id"] for r in s.search("jwt", mode="keyword"))
    hy = s.search("jwt", mode="hybrid")
    assert hy and hy[0]["id"] == a["id"]


def test_backfill_embeds_plain_docs(store):
    s, _ = store
    a = s.store(content="JWT note")  # no embedder yet → no embedding
    assert not s._coll.find_one({"_id": a["id"]}).get("embedding")
    s._embedder = FakeEmbedder()
    res = s.embed_backfill()
    assert res["configured"] == 1 and res["embedded"] >= 1
    assert s._coll.find_one({"_id": a["id"]}).get("embedding")


def test_backfill_off_when_unconfigured(store):
    s, _ = store
    assert s.embed_backfill()["configured"] == 0


def test_duplicates_and_merge(store):
    s, _ = store
    s._embedder = FakeEmbedder()
    a = s.store(content="JWT auth decision", title="auth v1", tags=["auth"])
    b = s.store(content="JWT auth decision v2", title="auth v2", tags=["jwt"])
    s.store(content="postgres database", title="db")

    groups = s.duplicates(threshold=0.9)
    assert any({a["id"], b["id"]} <= set(g["ids"]) for g in groups)

    res = s.merge(a["id"], [b["id"]])
    assert res["kept"] == a["id"] and res["count"] == 1
    kept = s.get(a["id"], include_content=False)
    assert "auth" in kept["tags"] and "jwt" in kept["tags"]
    assert s.get(b["id"], include_content=False).get("archived_at")


def test_duplicates_empty_without_embeddings(store):
    s, _ = store
    s.store(content="one")
    assert s.duplicates() == []


def test_cf_error_detail_parses_cloudflare_errors():
    from memory_mcp.embeddings import _cf_detail

    body = b'{"success":false,"errors":[{"code":10000,"message":"Authentication error"}]}'
    detail = _cf_detail(body)
    assert "Authentication error" in detail and "(code 10000)" in detail
    assert _cf_detail(b"not json") == ""


def test_diagnose_disabled_and_missing_token():
    from memory_mcp.config import Config
    from memory_mcp.embeddings import diagnose

    assert diagnose(Config())["ok"] is True
    miss = diagnose(Config(embedding_provider="cloudflare", r2_account_id="acct"))
    assert miss["ok"] is False and "token" in miss["message"].lower()


def test_diagnose_401_invalid_token(monkeypatch):
    from memory_mcp import embeddings
    from memory_mcp.config import Config

    cfg = Config(embedding_provider="cloudflare", r2_account_id="acct", cf_api_token="bad")

    def fake_request(url, token, *, payload=None):
        raise embeddings.EmbeddingError("HTTP 401 Unauthorized — Invalid API Token")

    monkeypatch.setattr(embeddings, "_request", fake_request)
    res = embeddings.diagnose(cfg)
    assert res["ok"] is False and "invalid" in res["message"].lower()


def test_diagnose_401_valid_token_points_at_permissions(monkeypatch):
    from memory_mcp import embeddings
    from memory_mcp.config import Config

    cfg = Config(embedding_provider="cloudflare", r2_account_id="acct", cf_api_token="good")

    def fake_request(url, token, *, payload=None):
        if "tokens/verify" in url:
            return {"success": True}
        raise embeddings.EmbeddingError("HTTP 403 Forbidden — not authorized")

    monkeypatch.setattr(embeddings, "_request", fake_request)
    res = embeddings.diagnose(cfg)
    assert res["ok"] is False and "workers ai" in res["message"].lower()


def test_diagnose_401_account_mismatch(monkeypatch):
    from memory_mcp import embeddings
    from memory_mcp.config import Config

    cfg = Config(embedding_provider="cloudflare", r2_account_id="wanted", cf_api_token="good")

    def fake_request(url, token, *, payload=None):
        if "tokens/verify" in url:
            return {"success": True}
        if url.endswith("/accounts?per_page=50"):
            return {"success": True, "result": [{"id": "other-account"}]}
        raise embeddings.EmbeddingError(
            "HTTP 401 Unauthorized — Authentication error (code 10000)"
        )

    monkeypatch.setattr(embeddings, "_request", fake_request)
    res = embeddings.diagnose(cfg)
    assert res["ok"] is False
    assert "other-account" in res["message"] and "wanted" in res["message"]


def test_diagnose_success(monkeypatch):
    from memory_mcp import embeddings
    from memory_mcp.config import Config

    cfg = Config(
        embedding_provider="cloudflare", r2_account_id="acct",
        cf_api_token="ok", embedding_dims=3,
    )

    def fake_request(url, token, *, payload=None):
        return {"success": True, "result": {"data": [[0.1, 0.2, 0.3]]}}

    monkeypatch.setattr(embeddings, "_request", fake_request)
    res = embeddings.diagnose(cfg)
    assert res["ok"] is True and "3-dim" in res["message"]


def test_embedder_uses_cf_account_id_not_r2(monkeypatch):
    from memory_mcp.config import Config
    from memory_mcp.embeddings import CloudflareEmbedder
    from memory_mcp import embeddings

    seen = {}

    def fake_request(url, token, *, payload=None):
        seen["url"] = url
        return {"success": True, "result": {"data": [[0.1, 0.2, 0.3]]}}

    monkeypatch.setattr(embeddings, "_request", fake_request)
    cfg = Config(
        embedding_provider="cloudflare",
        r2_account_id="r2acct",
        cf_account_id="aiacct",
        cf_api_token="tok",
        embedding_dims=3,
    )
    CloudflareEmbedder(cfg).embed_one("x")
    assert "aiacct" in seen["url"]
    assert "r2acct" not in seen["url"]


def test_embedding_account_id_falls_back_to_r2():
    from memory_mcp.config import Config

    assert Config(r2_account_id="r2").embedding_account_id == "r2"
    assert Config(cf_account_id="ai", r2_account_id="r2").embedding_account_id == "ai"
