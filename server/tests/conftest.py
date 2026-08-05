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

# Make the package importable when running from server/.
sys.path.insert(0, ".")

from memory_mcp.config import Config  # noqa: E402

try:
    import mongomock  # type: ignore[import-not-found]
    HAS_MONGOMOCK = True
except ImportError:
    HAS_MONGOMOCK = False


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

    def put_md(self, key: str, body: str) -> tuple[str, int]:
        import hashlib
        data = body.encode("utf-8")
        self.objects[key] = data
        # Use a content-derived hash so distinct uploads get distinct etags
        # (real R2/S3 uses an MD5-based etag; a length-only scheme collides).
        digest = hashlib.md5(data).hexdigest()[:8]
        return f"etag-{digest}", len(data)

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
        digest = hashlib.md5(data).hexdigest()[:8]
        return {"etag": f"etag-{digest}", "bytes": len(data), "content_type": "text/markdown"}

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
