"""Pytest configuration and shared fixtures.

Tests avoid hitting real MongoDB/R2 by:
  - building a Config directly (bypassing env/file resolution)
  - mocking the R2 client with an in-memory fake
  - using mongomock's MongoClient when available; otherwise skipping DB tests

Run: `pytest` from server/  (pip install -e ".[test]")
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Dict

import pytest

# Never let tests read or write the developer's (or production host's)
# ~/.config/memory. The web_with_store / audit_web fixtures used to call
# Config.save() without this, which overwrote live Mongo/R2 credentials.
_BACKEND_ENV = (
    "MONGODB_URI",
    "MONGODB_DB",
    "R2_ACCOUNT_ID",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "R2_BUCKET",
    "R2_ENDPOINT",
    "CF_API_TOKEN",
    "CLOUDFLARE_API_TOKEN",
    "CF_ACCOUNT_ID",
)


@pytest.fixture(autouse=True)
def _isolate_memory_config(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    for key in _BACKEND_ENV:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _disable_live_wrangler(monkeypatch):
    """Unit tests must not call the real Wrangler CLI or Cloudflare APIs."""
    import memory_mcp.wrangler_creds as wc

    monkeypatch.setattr(wc, "find_wrangler", lambda: "")
    wc.clear_cache()

# Make the package importable when running from server/.
sys.path.insert(0, ".")

from memory_mcp.config import Config  # noqa: E402

try:
    import mongomock  # type: ignore[import-not-found]
    HAS_MONGOMOCK = True
except ImportError:
    HAS_MONGOMOCK = False


@pytest.fixture(autouse=True)
def _bind_server_mongo():
    """Users, tokens, OAuth and webhooks live in Mongo; unit tests use mongomock."""
    from memory_mcp import mongo_db

    if not HAS_MONGOMOCK:
        yield
        mongo_db.bind_test_client(None)
        return
    mongo_db.bind_test_client(mongomock.MongoClient(), db="test_memory")
    yield
    mongo_db.bind_test_client(None)


def _base_config() -> Config:
    """A complete, fake Config suitable for constructing MemoryStore."""
    return Config(
        mongodb_uri="mongodb://test/example",
        mongodb_db="test_memory",
        memory_collection="memories",
        r2_account_id="acct",
        r2_access_key_id="key",
        r2_secret_access_key="secret",
        r2_bucket="test-bucket",
        r2_endpoint="https://acct.r2.cloudflarestorage.com",
        r2_presign_ttl=60,
    )


@pytest.fixture
def cfg() -> Config:
    return _base_config()


class FakeR2:
    """In-memory R2 stand-in: dict of key → bytes, plus etag/bytes."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.objects: Dict[str, bytes] = {}

    def bucket_exists(self) -> bool:
        return True

    def create_bucket(self) -> None:
        pass

    def put_md(
        self,
        key: str,
        body: str,
        *,
        if_match=None,
        if_none_match=None,
    ) -> tuple[str, int]:
        import hashlib
        data = body.encode("utf-8")
        current = self.objects.get(key)
        current_etag = hashlib.md5(current).hexdigest() if current is not None else None
        if if_none_match == "*" and current is not None:
            from memory_mcp.r2 import R2Conflict
            raise R2Conflict(f"R2 object already exists: {key}")
        if if_match is not None and current_etag != if_match.strip('"'):
            from memory_mcp.r2 import R2Conflict
            raise R2Conflict(f"R2 object changed before conditional write: {key}")
        self.objects[key] = data
        # Real R2/S3 reports the bare MD5 hex for single-part uploads; the
        # store's etag-guarded restore compares against exactly that.
        return hashlib.md5(data).hexdigest(), len(data)

    def get_md(self, key: str) -> str:
        if key not in self.objects:
            from memory_mcp.r2 import R2Error
            raise R2Error(f"R2 object not found: {key}")
        return self.objects[key].decode("utf-8")

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def head(self, key):
        import hashlib
        if key not in self.objects:
            return None
        data = self.objects[key]
        return {"etag": hashlib.md5(data).hexdigest(), "bytes": len(data), "content_type": "text/markdown"}

    def list_md(self, prefix: str = "memories/") -> list:
        return sorted(k for k in self.objects if k.startswith(prefix))

    def presign(self, key: str, expires_in=None) -> str:
        return f"https://r2.example/{key}?presigned"

    def public_url(self, key: str):
        base = self.cfg.r2_public_base
        return f"{base}/{key}" if base else None


@pytest.fixture
def store(cfg, monkeypatch):
    """A MemoryStore backed by mongomock + FakeR2 (skip if mongomock absent)."""
    if not HAS_MONGOMOCK:
        pytest.skip("mongomock not installed (pip install mongomock)")

    import mongomock  # type: ignore[import-not-found]
    client = mongomock.MongoClient()

    from memory_mcp import store as store_mod
    fake_r2 = FakeR2(cfg)

    # Patch the R2Client constructor inside store.py so MemoryStore gets our fake.
    monkeypatch.setattr(store_mod, "R2Client", lambda c: fake_r2)

    s = store_mod.MemoryStore(cfg, mongo_client=client)
    yield s, fake_r2


@pytest.fixture
def utcnow():
    return datetime.now(timezone.utc)
