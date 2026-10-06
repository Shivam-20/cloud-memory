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
