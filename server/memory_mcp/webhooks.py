"""Best-effort webhook delivery with a small in-memory delivery log.

Targets are the host-level ``MEMORY_WEBHOOK_URL`` (env, always on when set)
plus admin-managed webhooks stored in the Mongo ``webhooks`` collection.
Every attempt (success, failure, or skipped-when-unset) is recorded in a
bounded in-memory deque and exposed read-only via ``GET /api/webhooks`` for
the admin UI.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from . import mongo_db, sqlite_migration
from .mongo_db import StoreUnavailable

log = logging.getLogger(__name__)

WEBHOOKS_COLLECTION = "webhooks"

_LOG: Deque[Dict[str, Any]] = deque(maxlen=100)
_LOCK = threading.Lock()

WEBHOOK_EVENTS = (
    "test",
    "memory.stored",
    "memory.updated",
    "memory.deleted",
    "memory.archived",
    "memory.unarchived",
    "memory.restored",
    "memory.purged",
    "memory.bulk_edited",
    "memory.bulk_deleted",
    "memory.bulk_archived",
    "memory.bulk_unarchived",
    "memory.tag_renamed",
    "memory.tag_deleted",
    # The bridge to the LLM Board: fired when a note tagged llm-board-pick is
    # stored, with the note as the card payload. Targets filter on just this
    # event so the board is not hit by ordinary memory activity.
    "llm-board-pick",
)

# X-Webhook-Secret header bounds; optional per target.
SECRET_MIN = 8
SECRET_MAX = 200


def _validate_secret(secret: Optional[str]) -> Optional[str]:
    s = (secret or "").strip()
    if not s:
        return None
    if len(s) < SECRET_MIN or len(s) > SECRET_MAX:
        raise ValueError(f"webhook secret must be {SECRET_MIN}..{SECRET_MAX} characters")
    if any(c in s for c in "\r\n"):
        raise ValueError("webhook secret must not contain newlines")
    return s


def webhook_url() -> str:
    return (os.environ.get("MEMORY_WEBHOOK_URL") or "").strip()


def _validate_url(url: str) -> str:
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        raise ValueError("webhook URL must start with http:// or https://")
    if len(u) > 500:
        raise ValueError("webhook URL too long (max 500)")
    return u


def _validate_events(events: Optional[List[str]]) -> List[str]:
    if not events:
        return []
    out: List[str] = []
    for raw in events:
        e = (raw or "").strip()
        if not e or e in out:
            continue
        if e not in WEBHOOK_EVENTS:
            raise ValueError(f"unknown event: {e}")
        out.append(e)
    return out


def _matches(hook: Dict[str, Any], event: str) -> bool:
    events = hook.get("events") or []
    return not events or event in events


def _doc_to_hook(doc: Dict[str, Any], *, include_secret: bool = False) -> Dict[str, Any]:
    events = doc.get("events") or []
    secret = doc.get("secret")
    hook = {
        "id": doc["_id"],
        "url": doc.get("url") or "",
        "events": [str(e) for e in events if isinstance(e, str)],
        "enabled": bool(doc.get("enabled")),
        "created_at": doc.get("created_at"),
        # The secret itself never leaves the server; the UI shows whether one
        # is set, and delivery sends it as the X-Webhook-Secret header.
        "secret_set": bool(secret),
    }
    if include_secret:
        hook["secret"] = secret or None
    return hook


def _setup(db: Any) -> None:
    db[WEBHOOKS_COLLECTION].create_index("seq")
    sqlite_migration.migrate_tokens_db(db)


class WebhookStore:
    """Admin-managed webhook targets (Mongo ``webhooks``)."""

    def __init__(self, path: Optional[str] = None):
        # ``path`` is ignored (kept so older tests/callers still construct).
        self._path = path

    @staticmethod
    def _coll() -> Any:
        return mongo_db.ensure_once("webhooks", _setup)[WEBHOOKS_COLLECTION]

    def add(
        self,
        url: str,
        events: Optional[List[str]] = None,
        enabled: bool = True,
        secret: Optional[str] = None,
    ) -> Dict[str, Any]:
        u = _validate_url(url)
        ev = _validate_events(events)
        sec = _validate_secret(secret)
        doc = {
            "_id": uuid.uuid4().hex[:12],
            "url": u,
            "events": ev,
            "enabled": bool(enabled),
            "created_at": int(time.time()),
            "secret": sec,
            "seq": time.time_ns() // 1000,
        }
        self._coll().insert_one(doc)
        return _doc_to_hook(doc)

    def list(self) -> List[Dict[str, Any]]:
        return [_doc_to_hook(d) for d in self._coll().find({}).sort("seq", 1)]

    def get(self, hook_id: str) -> Optional[Dict[str, Any]]:
        doc = self._coll().find_one({"_id": hook_id})
        return _doc_to_hook(doc) if doc else None

    def update(
        self,
        hook_id: str,
        *,
        url: Optional[str] = None,
        events: Optional[List[str]] = None,
        enabled: Optional[bool] = None,
        secret: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        fields: Dict[str, Any] = {}
        if url is not None:
            fields["url"] = _validate_url(url)
        if events is not None:
            fields["events"] = _validate_events(events)
        if enabled is not None:
            fields["enabled"] = bool(enabled)
        # None keeps the stored secret; "" clears it; a value replaces it
        if secret is not None:
            fields["secret"] = _validate_secret(secret)
        if not fields:
            return self.get(hook_id)
        doc = self._coll().find_one_and_update(
            {"_id": hook_id}, {"$set": fields}, return_document=ReturnDocument.AFTER
        )
        return _doc_to_hook(doc) if doc else None

    def delete(self, hook_id: str) -> bool:
        return self._coll().delete_one({"_id": hook_id}).deleted_count > 0

    def _list_raw(self) -> List[Dict[str, Any]]:
        """Rows with secrets, for delivery only. Never exposed via the API."""
        return [_doc_to_hook(d, include_secret=True) for d in self._coll().find({}).sort("seq", 1)]


def targets_for(event: str) -> List[Dict[str, Any]]:
    """All live targets for ``event``: env URL first, then managed webhooks.

    Managed targets carry their optional secret so delivery can authenticate
    with an ``X-Webhook-Secret`` header.
    """
    out: List[Dict[str, Any]] = []
    env = webhook_url()
    if env:
        out.append({"id": "env", "url": env, "source": "env"})
    try:
        managed = WebhookStore()._list_raw()
    except (StoreUnavailable, PyMongoError):
        log.warning("webhooks: managed targets unavailable", exc_info=True)
        managed = []
    for hook in managed:
        if hook["enabled"] and _matches(hook, event):
            out.append(
                {
                    "id": hook["id"],
                    "url": hook["url"],
                    "source": "db",
                    "secret": hook.get("secret"),
                }
            )
    return out


def recent(limit: int = 20) -> List[Dict[str, Any]]:
    """Most recent deliveries, newest first."""
    with _LOCK:
        return list(_LOG)[-max(1, int(limit)):][::-1]


def _record(entry: Dict[str, Any]) -> None:
    with _LOCK:
        _LOG.append(entry)


def _deliver(url: str, event: str, payload: Dict[str, Any], timeout: float,
             secret: Optional[str] = None) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "ts": int(time.time()),
        "event": event,
        "ok": False,
        "secret_used": bool(secret),
    }
    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if secret:
        headers["X-Webhook-Secret"] = secret
    body = json.dumps({"event": event, "payload": payload}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            entry["ok"] = 200 <= int(r.status) < 300
            entry["status"] = int(r.status)
    except Exception as exc:  # noqa: BLE001
        entry["error"] = str(exc)
    return entry


def fire(
    event: str,
    payload: Dict[str, Any],
    *,
    timeout: float = 8.0,
    only: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """POST ``{"event", "payload"}`` to every matching target; record each.

    ``only`` overrides target selection (used by the per-webhook test button).
    Never raises.
    """
    targets = only if only is not None else targets_for(event)
    if not targets:
        entry = {
            "ts": int(time.time()),
            "event": event,
            "ok": False,
            "skipped": True,
            "error": "no webhook targets",
        }
        _record(entry)
        return [entry]
    results: List[Dict[str, Any]] = []
    for target in targets:
        entry = _deliver(
            target["url"], event, payload, timeout, secret=target.get("secret")
        )
        entry["url"] = target["url"]
        entry["webhook_id"] = target["id"]
        entry["source"] = target.get("source", "db")
        _record(entry)
        results.append(entry)
    return results
