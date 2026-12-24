"""Shared MongoDB handle for the server-side stores (users, tokens, OAuth, webhooks).

One ``MongoClient`` per process, rebuilt only when the resolved connection
settings change (env vars, ``config.toml`` or ``creds.db`` mtime). Building a
client per call was fine for rare admin actions but not for bearer-token
checks on every request.

``creds.db`` stays local on purpose: it holds the Mongo URI, so it is the
bootstrap needed to reach Mongo at all.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Optional, Set, Tuple

from pymongo import MongoClient

from .config import Config, config_path, creds_path
from .store import MONGO_CLIENT_KWARGS

log = logging.getLogger(__name__)


class StoreUnavailable(Exception):
    """Raised when MongoDB is not configured for the server-side stores."""


_lock = threading.Lock()
_test_client: Optional[Any] = None
_test_db: Optional[str] = None
_client: Optional[MongoClient] = None
_client_key: Optional[Tuple[Any, ...]] = None
_db_name: str = ""
_done: Set[str] = set()


def _mtime(path: Any) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


def _settings_key() -> Tuple[Any, ...]:
    return (
        os.environ.get("MONGODB_URI", ""),
        os.environ.get("MONGODB_DB", ""),
        str(config_path()),
        _mtime(config_path()),
        _mtime(creds_path()),
    )


def bind_test_client(client: Optional[Any], db: str = "test_memory") -> None:
    """Tests: pin every store to a mongomock client (``None`` clears it)."""
    global _test_client, _test_db
    with _lock:
        _test_client = client
        _test_db = db if client is not None else None
        _done.clear()


def _check_recovery(db: Any) -> Any:
    if db.system_restore_journal.find_one({"_id": "restore"}, {"_id": 1}):
        raise StoreUnavailable("Offline recovery in progress")
    return db


def get_db() -> Any:
    """The configured database, or ``StoreUnavailable`` when Mongo isn't set."""
    global _client, _client_key, _db_name
    if _test_client is not None:
        return _check_recovery(_test_client[_test_db or "test_memory"])
    key = _settings_key()
    with _lock:
        if _client is not None and key == _client_key:
            return _client[_db_name]
        cfg = Config.load(allow_partial=True)
        if not cfg.is_mongo_configured():
            raise StoreUnavailable("MongoDB is not configured")
        old = _client
        candidate = MongoClient(cfg.mongodb_uri, **MONGO_CLIENT_KWARGS)
        try:
            _check_recovery(candidate[cfg.mongodb_db])
        except Exception:
            candidate.close()
            raise
        _client = candidate
        _client_key = key
        _db_name = cfg.mongodb_db
        _done.clear()
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                log.debug("mongo_db: closing the previous client failed", exc_info=True)
        return _client[_db_name]


def ensure_once(
    name: str, fn: Callable[[Any], None], *, raise_on_error: bool = False
) -> Any:
    """Run ``fn(db)`` (indexes, one-shot migration) once per process per client.

    By default a failure is logged and retried on the next call rather than
    raised. Security-sensitive state stores may set ``raise_on_error`` when
    successful setup (such as a TTL index) is required for their invariants.
    """
    db = get_db()
    if name in _done:
        return db
    try:
        fn(db)
    except Exception:  # noqa: BLE001
        log.warning("mongo_db: setup %s failed", name, exc_info=True)
        if raise_on_error:
            raise
        return db
    _done.add(name)
    return db
