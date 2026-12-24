"""Opt-in, content-free context receipts and per-actor feedback."""
from datetime import datetime, timedelta, timezone
import hashlib
import os
import secrets

from pymongo.errors import PyMongoError

from .access import AccessDenied
from .store import NotFound, StoreError


def actor_key(access):
    if access is None:
        return "local"
    identity = access.identity
    if identity.token_id:
        return "token:" + identity.token_id
    if getattr(identity, "principal_id", None):
        return "user:" + identity.principal_id
    if identity.kind == "admin":
        return "admin:" + identity.name
    raise AccessDenied("A stable principal is required")


def enabled():
    return os.getenv("MEMORY_CONTEXT_EVENTS") == "1"


def now():
    return datetime.now(timezone.utc)


def adjustment(row, vote):
    delta = {"useful": .08, "irrelevant": -.08, "outdated": -.1}.get(vote, 0)
    date = row.get("updated_at")
    if date and not row.get("pinned") and row.get("importance") != "critical":
        try:
            updated = datetime.fromisoformat(date)
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            age = now() - updated
            delta -= min(.05, max(0, age.days) / 7300)
        except (TypeError, ValueError):
            pass
    return max(-.1, min(.1, delta))


def compare(store, rows, access):
    """Compute shadow ranking only. Never change production order."""
    if not enabled() or not rows:
        return []
    votes = store._db.context_votes.find({
        "actor": actor_key(access), "memory_id": {"$in": [r["id"] for r in rows]},
        "expires_at": {"$gt": now()},
    })
    values = {(v["memory_id"], v["version"]): v["vote"] for v in votes}
    ranked = []
    for i, row in enumerate(rows):
        vote = values.get((row["id"], row["version"]))
        baseline = 1 / (1 + i / 20)
        ranked.append((baseline * (1 + adjustment(row, vote)), row["id"]))
    return [mid for _, mid in sorted(ranked, reverse=True)]


def record(store, result, access, client, rows, operation="context"):
    if not enabled():
        return result
    stamp = now()
    rid = secrets.token_hex(16)
    sources = [{"id": r["id"], "version": r["version"]} for r in result["sources"]]
    try:
        events = store._db.context_events
        events.create_index("expires_at", expireAfterSeconds=0)
        events.create_index([("actor", 1), ("created_at", -1)])
        order = compare(store, rows, access)
        ids = {s["id"] for s in sources}
        events.insert_one({
            "_id": rid, "actor": actor_key(access), "client": client,
            "workspace": result["selection"]["workspace"], "operation": operation,
            "created_at": stamp, "expires_at": stamp + timedelta(days=30),
            "feedback_until": stamp + timedelta(minutes=30),
            "outcome": "partial" if result["warnings"] else "ok", "sources": sources,
            "shadow_order": [mid for mid in order if mid in ids],
        })
        result["retrieval_id"] = rid
    except (PyMongoError, AccessDenied):
        result["warnings"].append("Context audit unavailable. Feedback disabled for this request.")
    return result


def feedback(store, retrieval_id, memory_id, vote, *, access=None):
    if access:
        access.require("memory:read")
        access.require("memory:write")
    if not enabled() or vote not in ("useful", "irrelevant", "outdated"):
        raise ValueError("Feedback disabled or invalid vote")
    actor = actor_key(access)
    event = store._db.context_events.find_one({
        "_id": retrieval_id, "actor": actor, "feedback_until": {"$gt": now()},
    })
    ref = next((s for s in (event or {}).get("sources", []) if s["id"] == memory_id), None)
    if not ref:
        raise AccessDenied("Unknown or expired retrieval")
    doc = store.get(memory_id, include_content=False, access=access)
    if doc["version"] != ref["version"] or doc.get("archived_at"):
        raise ValueError("Retrieve the current version before rating")
    key = hashlib.sha256(f"{actor}:{memory_id}:{ref['version']}".encode()).hexdigest()
    votes = store._db.context_votes
    votes.create_index("expires_at", expireAfterSeconds=0)
    votes.update_one({"_id": key}, {"$set": {
        "actor": actor, "workspace": event["workspace"], "memory_id": memory_id,
        "version": ref["version"], "vote": vote, "updated_at": now(),
        "expires_at": now() + timedelta(days=90),
    }}, upsert=True)
    return {"memory_id": memory_id, "vote": vote, "version": ref["version"]}


def audit(store, *, access=None, workspace=None, since=None, client=None, memory_id=None,
          limit=50, skip=0):
    if access:
        access.require("memory:read")
    if not enabled():
        return {"events": [], "enabled": False}
    query = {"actor": actor_key(access), "expires_at": {"$gt": now()}}
    if workspace:
        query["workspace"] = workspace
    if since:
        query["created_at"] = {"$gte": datetime.fromisoformat(since.replace("Z", "+00:00"))}
    if client:
        query["client"] = client
    if memory_id:
        query["sources.id"] = memory_id
    events = []
    for event in store._db.context_events.find(query).sort("created_at", -1).skip(
        max(skip, 0)
    ).limit(max(1, min(limit, 100))):
        visible = []
        for ref in event["sources"]:
            try:
                store.get(ref["id"], include_content=False, access=access)
            except (AccessDenied, StoreError, NotFound):
                continue
            visible.append(ref)
        if not visible or (memory_id and not any(r["id"] == memory_id for r in visible)):
            continue
        events.append({"retrieval_id": event["_id"], "sources": visible,
                       "created_at": event["created_at"].isoformat(),
                       **{k: event[k] for k in ("client", "operation", "outcome", "workspace")}})
    return {"enabled": True, "events": events}


def observed(store, rows, access, client, operation):
    """Capture only identifiers actually returned by transport-level reads."""
    if enabled() and rows:
        groups = {}
        for row in rows:
            workspace = row.get("workspace_slug") or row.get("project") or "__unassigned__"
            groups.setdefault(workspace, []).append({"id": row["id"], "version": row.get("version", 1)})
        for workspace, refs in groups.items():
            record(store, {"selection": {"workspace": workspace}, "sources": refs, "warnings": []},
                   access, client, [], operation)
    return rows


def rank(store, rows, access):
    """Opt-in bounded reranking. Default keeps the established order."""
    if os.getenv("MEMORY_CONTEXT_RERANK") != "1" or not enabled():
        return rows
    try:
        order = compare(store, rows, access)
    except (PyMongoError, AccessDenied):
        return rows
    position = {mid: i for i, mid in enumerate(order)}
    return [dict(row, _context_score=1/(1+position[row["id"]]))
            for row in sorted(rows, key=lambda row: position[row["id"]])]
