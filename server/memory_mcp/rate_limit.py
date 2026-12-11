"""Token-bucket rate limiter for the hosted HTTP API.

Default is off (MEMORY_RATE_LIMIT_PER_MIN=0) so local tests and agents are
unchanged. When set, each identity (token id, else client IP) gets that many
requests per minute. Mongo-backed installs use UTC-aligned minute buckets for
atomic enforcement across processes; Mongo-free installs use a rolling window.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Deque, Dict, Optional, Tuple

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

_lock = threading.Lock()
_hits: Dict[str, Deque[float]] = defaultdict(deque)
_SWEEP_INTERVAL = 30.0  # seconds between idle-key sweeps
_MAX_KEYS = 1024  # force a sweep when the map grows past this
_last_sweep = 0.0
_COLLECTION = "http_rate_limits"

SKIP_PATHS = frozenset({"/api/health", "/api/ready", "/metrics", "/api/login", "/sw.js", "/manifest.webmanifest"})


def reset_for_tests() -> None:
    global _last_sweep
    with _lock:
        _hits.clear()
        _last_sweep = 0.0


def _sweep_locked(now: float, window: float) -> None:
    """Drop expired hits and delete identities with no activity left."""
    cutoff = now - window
    for key in list(_hits.keys()):
        q = _hits[key]
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            del _hits[key]


def limit_per_min() -> int:
    raw = (os.environ.get("MEMORY_RATE_LIMIT_PER_MIN") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return 0
    try:
        from memory_mcp.config import Config

        return max(0, int(Config.load(allow_partial=True).rate_limit_per_min or 0))
    except Exception:  # noqa: BLE001
        return 0


def _identity(request) -> str:  # noqa: ANN001 — Starlette Request
    auth = getattr(getattr(request, "state", None), "auth", None)
    tid = getattr(auth, "token_id", None) if auth is not None else None
    if tid:
        return f"tok:{tid}"
    ip = ""
    try:
        from memory_mcp.web.api_tokens import client_ip_from_request

        ip = client_ip_from_request(request) or ""
    except Exception:  # noqa: BLE001
        ip = getattr(getattr(request, "client", None), "host", "") or ""
    return f"ip:{ip or 'unknown'}"


_NO_SHARED_STORE = object()


def _check_mongo(identity: str, limit: int, now: float):
    """Atomically consume a slot in the current minute across server processes.

    Return ``_NO_SHARED_STORE`` only when Mongo isn't configured. Configured but
    unavailable Mongo must fail closed rather than silently disabling limits.
    """
    from memory_mcp.mongo_db import StoreUnavailable, ensure_once, get_db

    try:
        get_db()
    except StoreUnavailable:
        return _NO_SHARED_STORE  # local/self-hosted without Mongo
    try:
        coll = ensure_once(
            "http_rate_limits_ttl",
            lambda shared_db: shared_db[_COLLECTION].create_index("expires_at", expireAfterSeconds=0),
            raise_on_error=True,
        )[_COLLECTION]

        bucket = int(now // 60)
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        doc_id = f"{bucket}:{key}"
        expires = datetime.fromtimestamp((bucket + 1) * 60 + 120, tz=timezone.utc)
        query = {"_id": doc_id, "count": {"$lt": limit}}
        doc = coll.find_one_and_update(query, {"$inc": {"count": 1}}, return_document=ReturnDocument.AFTER)
        if doc is None:
            try:
                coll.insert_one({"_id": doc_id, "count": 1, "expires_at": expires})
                count = 1
            except DuplicateKeyError:
                # Another worker inserted the bucket or consumed the final slot.
                doc = coll.find_one_and_update(query, {"$inc": {"count": 1}}, return_document=ReturnDocument.AFTER)
                count = int(doc["count"]) if doc else limit + 1
        else:
            count = int(doc["count"])
        if count > limit:
            return max(1, int((bucket + 1) * 60 - now) + 1), limit
        return None
    except Exception as exc:  # noqa: BLE001
        raise StoreUnavailable("MongoDB is configured but unavailable for rate limiting") from exc


def check(request) -> Optional[Tuple[int, int]]:  # noqa: ANN001
    """Return (retry_after_sec, limit) if over quota, else None."""
    path = request.url.path
    if path in SKIP_PATHS or path.startswith("/static"):
        return None
    limit = limit_per_min()
    if limit <= 0:
        return None
    now = time.time()
    window = 60.0
    key = _identity(request)
    shared = _check_mongo(key, limit, now)
    if shared is not _NO_SHARED_STORE:
        return shared
    global _last_sweep
    with _lock:
        if now - _last_sweep >= _SWEEP_INTERVAL or len(_hits) > _MAX_KEYS:
            _sweep_locked(now, window)
            _last_sweep = now
        q = _hits[key]
        cutoff = now - window
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            retry = max(1, int(q[0] + window - now) + 1)
            return retry, limit
        q.append(now)
    return None
