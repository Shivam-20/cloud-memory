"""Best-effort webhook delivery with a small in-memory delivery log.

The webhook URL comes from ``MEMORY_WEBHOOK_URL``. Every attempt (success,
failure, or skipped-when-unset) is recorded in a bounded in-memory deque and
exposed read-only via ``GET /api/webhooks`` for the admin UI.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from collections import deque
from typing import Any, Deque, Dict, List

_LOG: Deque[Dict[str, Any]] = deque(maxlen=50)
_LOCK = threading.Lock()


def webhook_url() -> str:
    return (os.environ.get("MEMORY_WEBHOOK_URL") or "").strip()


def recent(limit: int = 20) -> List[Dict[str, Any]]:
    """Most recent deliveries, newest first."""
    with _LOCK:
        return list(_LOG)[-max(1, int(limit)):][::-1]


def _record(entry: Dict[str, Any]) -> None:
    with _LOCK:
        _LOG.append(entry)


def fire(event: str, payload: Dict[str, Any], *, timeout: float = 8.0) -> Dict[str, Any]:
    """POST ``{"event", "payload"}`` to MEMORY_WEBHOOK_URL; record it. Never raises."""
    url = webhook_url()
    entry: Dict[str, Any] = {"ts": int(time.time()), "event": event, "ok": False}
    if not url:
        entry["skipped"] = True
        entry["error"] = "MEMORY_WEBHOOK_URL not set"
        _record(entry)
        return entry
    entry["url"] = url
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
    _record(entry)
    return entry
