"""User-wise audit trail (last 30 days) for the hosted memory web UI/API.

Events are written best-effort to a MongoDB ``audit_events`` collection with a
30-day TTL index. The actor is the resolved ``AuthIdentity`` — the admin
session name or the API token name (plus ``token_id`` for disambiguation).
Audit writes must never break the primary flows (store/search/login), so every
persistence failure is swallowed and logged.

Reading audit events requires an admin session cookie; Bearer API tokens are
never allowed to view them (see ``auth.ADMIN_COOKIE_ONLY_PREFIXES``).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from pymongo import MongoClient

from ..config import Config
from .api_tokens import AuthIdentity, client_ip_from_request

log = logging.getLogger(__name__)

AUDIT_COLLECTION = "audit_events"
AUDIT_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days
AUDIT_MAX_DAYS = 30
MAX_USER_AGENT = 200
MAX_TITLE = 120

# Report-once flags so we don't spam logs once per request.
_report: Dict[str, bool] = {}


def _report_once(key: str, msg: str) -> None:
    if not _report.get(key):
        _report[key] = True
        log.warning(msg)


def _ts_iso(ts: Optional[datetime]) -> Optional[str]:
    """Serialize a timestamp as UTC ISO-8601 with a ``Z`` suffix.

    Mongo/BSON often returns naive UTC datetimes. Without an explicit offset,
    browsers parse them as *local* time and relative labels (e.g. "5h ago") are
    wrong in non-UTC timezones. Always emit Zulu time.
    """
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    # Use Z rather than +00:00 — Date.parse treats both as UTC; Z is shorter.
    return ts.isoformat().replace("+00:00", "Z")


# Action prefixes behind the audit page's plain-language filter.
ACTION_CATEGORIES = {
    "memories": ("memory",),
    "signins": ("auth", "oauth"),
    "tokens": ("token",),
    "people": ("user", "signup"),
    "settings": ("config", "webhook", "organization"),
}


class AuditUnavailable(Exception):
    """Raised when the audit store cannot be used (e.g. Mongo not configured)."""


@dataclass
class AuditEvent:
    """One audit event. Actor identity + small, redacted metadata only."""

    actor_kind: str  # "admin" | "token" | "system"
    actor_name: str
    action: str
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    outcome: str = "success"  # "success" | "failure"
    token_id: Optional[str] = None
    ip: Optional[str] = None
    user_agent: Optional[str] = None
    details: Optional[Dict[str, Any]] = None
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_doc(self) -> Dict[str, Any]:
        return {
            "_id": uuid.uuid4().hex,
            "ts": self.ts,
            "actor_kind": self.actor_kind,
            "actor_name": self.actor_name,
            "token_id": self.token_id,
            "action": self.action,
            "resource_type": self.resource_type,
            "resource_id": self.resource_id,
            "outcome": self.outcome,
            "ip": self.ip,
            "user_agent": self.user_agent,
            "details": self.details or {},
        }

    def public_dict(self) -> Dict[str, Any]:
        d = self.to_doc()
        d["ts"] = _ts_iso(self.ts)
        return d


class AuditStore:
    """Thin Mongo wrapper for ``audit_events`` (best-effort writes)."""

    def __init__(
        self,
        cfg: Optional[Config] = None,
        *,
        mongo_client: Optional[MongoClient] = None,
        collection: str = AUDIT_COLLECTION,
    ):
        self._cfg = cfg if cfg is not None else Config.load(allow_partial=True)
        self._client = mongo_client
        self._collection_name = collection
        self._coll = None
        self._indexes_done = False

    # ── Internals ──────────────────────────────────────────────────────
    def _resolve(self) -> None:
        """Resolve the Mongo collection, raising AuditUnavailable if Mongo is
        not configured. Keeps the client open for the store's lifetime (like
        MemoryStore); callers recreate the store per request."""
        if self._coll is not None:
            return
        if not self._cfg.is_mongo_configured():
            _report_once(
                "no_mongo",
                "audit: MongoDB not configured — audit events will not be stored",
            )
            raise AuditUnavailable("MongoDB is not configured")
        # Short selection timeout so a dead Mongo cannot stall login/mutations.
        # (Audit is best-effort; primary handlers must stay snappy.)
        client = self._client or MongoClient(
            self._cfg.mongodb_uri,
            serverSelectionTimeoutMS=2000,
            connectTimeoutMS=2000,
        )
        self._coll = client[self._cfg.mongodb_db][self._collection_name]

    # ── Indexes (idempotent, best-effort) ───────────────────────────────
    def ensure_indexes(self) -> bool:
        """Create the TTL + query indexes. Idempotent. Returns False if Mongo
        is unavailable (never raises)."""
        try:
            self._resolve()
        except AuditUnavailable:
            return False
        try:
            self._coll.create_index(
                [("ts", 1)], name="ttl_ts", expireAfterSeconds=AUDIT_TTL_SECONDS
            )
            self._coll.create_index(
                [("actor_name", 1), ("ts", -1)], name="actor_ts"
            )
            self._coll.create_index(
                [("action", 1), ("ts", -1)], name="action_ts"
            )
            self._coll.create_index(
                [("resource_type", 1), ("resource_id", 1), ("ts", -1)],
                name="resource",
            )
            self._indexes_done = True
            return True
        except Exception as exc:  # noqa: BLE001 — best-effort
            _report_once("index", f"audit: could not create indexes: {exc}")
            return False

    # ── Write ───────────────────────────────────────────────────────────
    def record(self, event: AuditEvent) -> bool:
        """Insert one event. Never raises: failures are swallowed and logged."""
        try:
            self._resolve()
            if not self._indexes_done:
                try:
                    self.ensure_indexes()
                except Exception:  # noqa: BLE001
                    pass
            self._coll.insert_one(event.to_doc())
            return True
        except AuditUnavailable:
            return False
        except Exception as exc:  # noqa: BLE001
            log.debug("audit: record failed: %s", exc)
            return False

    # ── Queries ─────────────────────────────────────────────────────────
    def list(
        self,
        *,
        actor_name: Optional[str] = None,
        action: Optional[str] = None,
        since: Optional[datetime] = None,
        limit: int = 50,
        skip: int = 0,
        category: Optional[str] = None,
        outcome: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Newest-first audit events. Returns {rows, total}. Raises
        AuditUnavailable when Mongo is not configured or the query fails."""
        try:
            self._resolve()
        except AuditUnavailable:
            raise
        filt: Dict[str, Any] = {}
        if actor_name:
            filt["actor_name"] = actor_name
        if action:
            filt["action"] = action
        elif category in ACTION_CATEGORIES:
            filt["action"] = {"$regex": f"^({'|'.join(ACTION_CATEGORIES[category])})\\."}
        if outcome:
            filt["outcome"] = outcome
        if since is not None:
            filt["ts"] = {"$gte": since}
        limit = max(1, min(int(limit), 200))
        skip = max(0, int(skip))
        try:
            cursor = self._coll.find(filt).sort("ts", -1).skip(skip).limit(limit)
            rows = [AuditStore._doc_to_public(doc) for doc in cursor]
            total = self._coll.count_documents(filt)
        except Exception as exc:  # noqa: BLE001
            log.debug("audit: list failed: %s", exc)
            raise AuditUnavailable("Audit query failed") from exc
        return {"rows": rows, "total": total}

    def actors_summary(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Per-user counts: [{actor_name, actor_kind, count, last_ts}]
        newest-first by count. Raises AuditUnavailable when unavailable."""
        try:
            self._resolve()
        except AuditUnavailable:
            raise
        match: Dict[str, Any] = {}
        if since is not None:
            match["ts"] = {"$gte": since}
        limit = max(1, min(int(limit), 200))
        try:
            pipeline = [
                {"$match": match},
                {
                    "$group": {
                        "_id": {"name": "$actor_name", "kind": "$actor_kind"},
                        "count": {"$sum": 1},
                        "last_ts": {"$max": "$ts"},
                    }
                },
                {"$sort": {"count": -1}},
                {"$limit": limit},
            ]
            cursor = self._coll.aggregate(pipeline)
            return [
                {
                    "actor_name": g["_id"]["name"],
                    "actor_kind": g["_id"]["kind"],
                    "count": g["count"],
                    "last_ts": _ts_iso(g.get("last_ts")),
                }
                for g in cursor
            ]
        except Exception as exc:  # noqa: BLE001
            log.debug("audit: actors_summary aggregate failed, falling back: %s", exc)
        # Fallback: client-side grouping (e.g. limited Mongo fakes).
        try:
            docs = list(self._coll.find(match))
        except Exception as exc:  # noqa: BLE001
            raise AuditUnavailable("Audit query failed") from exc
        counts: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for d in docs:
            key = (d.get("actor_name") or "?", d.get("actor_kind") or "system")
            entry = counts.setdefault(key, {"count": 0, "last_ts": None})
            entry["count"] += 1
            ts = d.get("ts")
            if ts is not None and (entry["last_ts"] is None or ts > entry["last_ts"]):
                entry["last_ts"] = ts
        rows: List[Dict[str, Any]] = []
        for (name, kind), e in counts.items():
            rows.append(
                {
                    "actor_name": name,
                    "actor_kind": kind,
                    "count": e["count"],
                    "last_ts": _ts_iso(e["last_ts"]),
                }
            )
        rows.sort(key=lambda r: r["count"], reverse=True)
        return rows[:limit]

    @staticmethod
    def _doc_to_public(doc: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": doc.get("_id"),
            "ts": _ts_iso(doc.get("ts")),
            "actor_kind": doc.get("actor_kind"),
            "actor_name": doc.get("actor_name"),
            "token_id": doc.get("token_id"),
            "action": doc.get("action"),
            "resource_type": doc.get("resource_type"),
            "resource_id": doc.get("resource_id"),
            "outcome": doc.get("outcome"),
            "ip": doc.get("ip"),
            "user_agent": doc.get("user_agent"),
            "details": doc.get("details") or {},
        }


# ── Request helpers ────────────────────────────────────────────────────────
def actor_from_request(request: Any) -> Tuple[str, str, Optional[str]]:
    """Return (kind, name, token_id) for the resolved caller."""
    state = getattr(request, "state", None)
    ident = getattr(state, "auth", None) if state is not None else None
    if isinstance(ident, AuthIdentity) and getattr(ident, "name", None):
        return ident.kind or "system", ident.name, ident.token_id
    return "system", "system", None


def client_meta(request: Any) -> Tuple[Optional[str], Optional[str]]:
    """Return (client_ip, truncated user_agent)."""
    ip = client_ip_from_request(request) or None
    ua = (request.headers.get("user-agent") or "").strip()[:MAX_USER_AGENT] or None
    return ip, ua


def from_request(
    request: Any,
    *,
    action: str,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    outcome: str = "success",
    details: Optional[Dict[str, Any]] = None,
    actor: Optional[Tuple[str, str, Optional[str]]] = None,
) -> AuditEvent:
    """Build an AuditEvent from a request (actor + client metadata).

    ``actor`` overrides the resolved caller, e.g. ``("admin", username, None)``
    for public endpoints like login where no session was resolved yet.
    """
    kind, name, token_id = actor if actor is not None else actor_from_request(request)
    ip, ua = client_meta(request)
    return AuditEvent(
        actor_kind=kind,
        actor_name=name,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome=outcome,
        token_id=token_id,
        ip=ip,
        user_agent=ua,
        details=details,
    )


def record_from_request(request: Any, **kwargs: Any) -> bool:
    """Best-effort audit write from a request. Never raises."""
    try:
        return AuditStore().record(from_request(request, **kwargs))
    except Exception:  # noqa: BLE001 — audit must never break the request
        log.debug("audit: record_from_request skipped")
        return False