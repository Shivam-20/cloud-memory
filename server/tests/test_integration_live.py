"""Live integration tests against REAL MongoDB Atlas + Cloudflare R2.

These tests are skipped automatically unless a complete config is available
(run `memory setup` or set the MONGODB_URI / R2_* env vars) AND the
environment variable MEMORY_LIVE_TESTS=1 is set. This guards against
accidental runs in CI or sandboxes without network access.

Run explicitly:
    MEMORY_LIVE_TESTS=1 pytest tests/test_integration_live.py -v -s

Each test writes a unique memory id (prefixed ``test-live-``) and cleans
up after itself so the bucket/collection is left pristine.
"""

from __future__ import annotations

import os
import time

import pytest

from memory_mcp.config import Config
from memory_mcp.store import MemoryStore, NotFound, StoreError

_LIVE = os.environ.get("MEMORY_LIVE_TESTS") == "1"


def _can_run() -> bool:
    """Only run if explicitly opted-in AND config is complete."""
    if not _LIVE:
        return False
    try:
        return Config.load(allow_partial=True).is_complete()
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _can_run(),
    reason="Set MEMORY_LIVE_TESTS=1 with a complete config to run live tests",
)


# ── Fixture: a real MemoryStore + cleanup ────────────────────────────────
@pytest.fixture(scope="module")
def live_store() -> MemoryStore:
    cfg = Config.load(allow_partial=True)
    store = MemoryStore(cfg)
    store.ensure_indexes()
    yield store


@pytest.fixture(autouse=True)
def _cleanup_created(live_store: MemoryStore):
    """Track every id we create and delete it after the test."""
    created: list[str] = []
    original_store = live_store.store
    original_update = live_store.update

    def _tracking_store(*args, **kwargs):
        result = original_store(*args, **kwargs)
        created.append(result["id"])
        return result

    def _tracking_update(mid, **kwargs):
        created.append(mid)
        return original_update(mid, **kwargs)

    live_store.store = _tracking_store  # type: ignore[method-assign]
    live_store.update = _tracking_update  # type: ignore[method-assign]
    yield
    live_store.store = original_store  # type: ignore[method-assign]
    live_store.update = original_update  # type: ignore[method-assign]
    # Cleanup: best-effort delete of every id we touched.
    for mid in set(created):
        try:
            live_store.delete(mid)
        except Exception:
            pass


# ── Connectivity ─────────────────────────────────────────────────────────
def test_r2_reachable(live_store: MemoryStore):
    d = live_store._r2.diagnose()
    assert d.ok, f"R2 not reachable: {d.message()}"


def test_mongo_ping(live_store: MemoryStore):
    assert live_store.ping() is True


# ── CRUD round-trip ──────────────────────────────────────────────────────
def test_store_get_update_delete_roundtrip(live_store: MemoryStore):
    # store
    created = live_store.store(
        content="Live test: we chose JWT over session cookies.",
        title="Auth Decision",
        type="decision",
        tags=["auth", "live-test"],
        scope="global",
        agent="pytest",
    )
    mid = created["id"]
    assert created["type"] == "decision"
    assert created["r2_key"] == f"memories/{mid}.md"
    assert created["r2_etag"]

    # get — content comes from real R2
    got = live_store.get(mid)
    assert "JWT" in got["content"]
    assert got["title"] == "Auth Decision"

    # download the raw .md from R2
    dl = live_store.download(mid)
    assert "type: decision" in dl["markdown"]
    assert "title: Auth Decision" in dl["markdown"]

    # update — rewrites R2 + Mongo
    updated = live_store.update(
        mid, content="Updated: we chose JWT RS256 specifically.", tags=["auth", "jwt"]
    )
    assert updated["tags"] == ["auth", "jwt"]
    assert updated["r2_etag"] != created["r2_etag"]  # etag changed on rewrite

    # verify R2 content changed
    got2 = live_store.get(mid)
    assert "RS256" in got2["content"]

    # delete — removes from both stores
    deleted = live_store.delete(mid)
    assert deleted["deleted"] is True
    with pytest.raises(NotFound):
        live_store.get(mid)


# ── Real full-text search ────────────────────────────────────────────────
def test_search_fulltext(live_store: MemoryStore):
    created = live_store.store(
        content="PostgreSQL is the chosen primary database for this project.",
        title="Database Choice",
        type="decision",
        tags=["db", "live-test"],
    )
    # Give Atlas a brief moment to index (text index updates are near-real-time).
    time.sleep(1)

    results = live_store.search("postgresql")
    matches = [r for r in results if r["id"] == created["id"]]
    assert len(matches) >= 1, "expected the stored memory to appear in search results"
    # Relevance score should be present and non-None from the real text index.
    assert "score" in matches[0]
    assert matches[0]["score"] is not None
    # Preview excludes full content.
    assert "content" not in matches[0]
    assert "snippet" in matches[0]


# ── Filtering ────────────────────────────────────────────────────────────
def test_list_filter_by_tag(live_store: MemoryStore):
    created = live_store.store(
        content="A live filtering test memory.",
        type="note",
        tags=["live-test", "filter-check"],
        scope="global",
    )
    listed = live_store.list(tags=["filter-check"])
    ids = [r["id"] for r in listed]
    assert created["id"] in ids


# ── Stats ────────────────────────────────────────────────────────────────
def test_stats_returns_structure(live_store: MemoryStore):
    st = live_store.stats()
    assert "total" in st and isinstance(st["total"], int)
    assert "by_type" in st
    assert "by_scope" in st
    assert st["collection"] == live_store._cfg.memory_collection


# ── Presigned URL ────────────────────────────────────────────────────────
def test_presign_url(live_store: MemoryStore):
    created = live_store.store(content="presign test", type="note", tags=["live-test"])
    url = live_store._r2.presign(created["r2_key"])
    assert url.startswith("https://")
    assert created["r2_key"] in url


# ── Error handling ───────────────────────────────────────────────────────
def test_get_nonexistent_raises_notfound(live_store: MemoryStore):
    with pytest.raises(NotFound):
        live_store.get("does-not-exist-12345")


def test_update_nonexistent_raises_notfound(live_store: MemoryStore):
    with pytest.raises(NotFound):
        live_store.update("nope-99999", content="x")


def test_store_empty_content_raises(live_store: MemoryStore):
    with pytest.raises(StoreError):
        live_store.store(content="   ")
