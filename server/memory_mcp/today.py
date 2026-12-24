"""Cheap cross-workspace counts for the dashboard's Today view."""
from datetime import datetime, timedelta, timezone

from .access import AccessDenied
from .capture import Inbox
from .retrieval import actor_key
from .store import _fold_unset_counts, _group_counts, _with_constraint

EXPIRING_DAYS = 7
EXPIRING_LIMIT = 20


def _iso(value):
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    return value


def _drafts(store, access):
    """Drafts awaiting this caller, or None when they cannot review any."""
    try:
        if access is not None:
            access.require("memory:write")
    except AccessDenied:
        return None
    inbox = Inbox(store, access, actor_key(access))
    # Same rows as the inbox listing, without its per-draft similarity search.
    return inbox.rows.count_documents(inbox.query(status={"$in": ["pending", "saving"]}))


def report(store, *, access=None):
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=1)
    workspace_filter, _, _ = store._workspace_filter(None, None)
    active = store._access_filter(
        _with_constraint({"archived_at": None}, workspace_filter or None),
        access, operation_scope="memory:read")
    added = _with_constraint({"created_at": {"$gte": since}}, active)
    by_agent = _fold_unset_counts(_group_counts(store._coll, "$agent", added))
    # expires_at has a TTL index: these are deleted for good once it passes.
    expiring = _with_constraint(
        {"expires_at": {"$gt": now, "$lte": now + timedelta(days=EXPIRING_DAYS)}}, active)
    items = []
    for doc in store._coll.find(expiring, {"embedding": 0}).sort("expires_at", 1).limit(EXPIRING_LIMIT):
        try:
            store._assert_access(access, doc)
        except AccessDenied:
            continue
        items.append({"id": doc["_id"], "title": doc.get("title"), "project": doc.get("project"),
                      "expires_at": _iso(doc["expires_at"])})
    return {
        "since": since.isoformat(),
        "added": store._coll.count_documents(added),
        "by_agent": by_agent,
        "drafts": _drafts(store, access),
        "expiring": {"days": EXPIRING_DAYS, "count": store._coll.count_documents(expiring), "items": items},
    }
