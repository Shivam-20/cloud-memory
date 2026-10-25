"""Best-effort webhook delivery with a small in-memory delivery log.

Targets are the host-level ``MEMORY_WEBHOOK_URL`` (env, always on when set)
plus admin-managed webhooks stored in the SQLite tokens.db (``webhooks``
table). Every attempt (success, failure, or skipped-when-unset) is recorded
in a bounded in-memory deque and exposed read-only via ``GET /api/webhooks``
for the admin UI.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.request
import uuid
from collections import deque
from contextlib import closing
from typing import Any, Deque, Dict, List, Optional

from .config import config_dir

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
)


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


def _row_to_hook(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        events = json.loads(row["events"] or "[]")
    except (TypeError, ValueError):
        events = []
    return {
        "id": row["id"],
        "url": row["url"],
        "events": [str(e) for e in events if isinstance(e, str)],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
    }


class WebhookStore:
    """Admin-managed webhook targets in the same SQLite file as API tokens."""

    def __init__(self, path: Optional[str] = None):
        self._path = path or str(config_dir() / "tokens.db")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS webhooks (
              id TEXT PRIMARY KEY,
              url TEXT NOT NULL,
              events TEXT NOT NULL DEFAULT '[]',
              enabled INTEGER NOT NULL DEFAULT 1,
              created_at INTEGER NOT NULL
            )
            """
        )
        return conn

    def add(
        self, url: str, events: Optional[List[str]] = None, enabled: bool = True
    ) -> Dict[str, Any]:
        u = _validate_url(url)
        ev = _validate_events(events)
        hook = {
            "id": uuid.uuid4().hex[:12],
            "url": u,
            "events": ev,
            "enabled": bool(enabled),
            "created_at": int(time.time()),
        }
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO webhooks (id, url, events, enabled, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (hook["id"], hook["url"], json.dumps(hook["events"]),
                 int(hook["enabled"]), hook["created_at"]),
            )
        return hook

    def list(self) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, url, events, enabled, created_at FROM webhooks"
                " ORDER BY rowid"
            ).fetchall()
        return [_row_to_hook(r) for r in rows]

    def get(self, hook_id: str) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, url, events, enabled, created_at FROM webhooks WHERE id = ?",
                (hook_id,),
            ).fetchone()
        return _row_to_hook(row) if row else None

    def update(
        self,
        hook_id: str,
        *,
        url: Optional[str] = None,
        events: Optional[List[str]] = None,
        enabled: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        current = self.get(hook_id)
        if not current:
            return None
        if url is not None:
            current["url"] = _validate_url(url)
        if events is not None:
            current["events"] = _validate_events(events)
        if enabled is not None:
            current["enabled"] = bool(enabled)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE webhooks SET url = ?, events = ?, enabled = ? WHERE id = ?",
                (current["url"], json.dumps(current["events"]),
                 int(current["enabled"]), hook_id),
            )
        return current

    def delete(self, hook_id: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM webhooks WHERE id = ?", (hook_id,))
        return cur.rowcount > 0


def targets_for(event: str) -> List[Dict[str, Any]]:
    """All live targets for ``event``: env URL first, then managed webhooks."""
    out: List[Dict[str, Any]] = []
    env = webhook_url()
    if env:
        out.append({"id": "env", "url": env, "source": "env"})
    for hook in WebhookStore().list():
        if hook["enabled"] and _matches(hook, event):
            out.append({"id": hook["id"], "url": hook["url"], "source": "db"})
    return out


def recent(limit: int = 20) -> List[Dict[str, Any]]:
    """Most recent deliveries, newest first."""
    with _LOCK:
        return list(_LOG)[-max(1, int(limit)):][::-1]


def _record(entry: Dict[str, Any]) -> None:
    with _LOCK:
        _LOG.append(entry)


def _deliver(url: str, event: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"ts": int(time.time()), "event": event, "ok": False}
    body = json.dumps({"event": event, "payload": payload}).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}
    )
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
        entry = _deliver(target["url"], event, payload, timeout)
        entry["url"] = target["url"]
        entry["webhook_id"] = target["id"]
        entry["source"] = target.get("source", "db")
        _record(entry)
        results.append(entry)
    return results
