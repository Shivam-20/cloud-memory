"""On-demand reports and authenticated, pull-based daily delivery."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pymongo.errors import DuplicateKeyError

from .access import AccessDenied
from .continuity import _workspace, sessions, _key
from .retrieval import actor_key, now as clock


def report(store, workspace, *, access=None, since=None, until=None):
    slug = _workspace(store, workspace, access)
    end = until or clock()
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    start = since or end - timedelta(days=1)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    items = {"decisions": [], "rules": [], "handoffs": [], "overdue": []}
    skip = 0
    while True:
        rows = store.list(workspace=slug, access=access, current_only=True, limit=200, skip=skip,
                          constraint={"$or": [{"expires_at": None}, {"expires_at": {"$gt": end}}]})
        for row in rows:
            item = {"id": row["id"], "title": row.get("title"), "url": "/api/memories/" + row["id"]}
            if start <= datetime.fromisoformat(row["updated_at"]) <= end:
                if row["type"] == "decision":
                    items["decisions"].append(item)
                if row["type"] == "preference" or row.get("pinned"):
                    items["rules"].append(item)
            review = (row.get("metadata") or {}).get("review_at")
            if isinstance(review, str):
                try:
                    date = datetime.fromisoformat(review.replace("Z", "+00:00"))
                    if (date if date.tzinfo else date.replace(tzinfo=timezone.utc)) <= end:
                        items["overdue"].append(item)
                except ValueError:
                    continue
        skip += len(rows)
        if len(rows) < 200:
            break
    items["handoffs"] = [{**s, "url": "/api/handoffs/" + s["id"]}
                         for s in sessions(store, slug, access=access)["sessions"]]
    return {"workspace": slug, "start": start.isoformat(), "end": end.isoformat(),
            "counts": {k: len(v) for k, v in items.items()}, "items": items}


def _subscriber(access):
    if not access or not (getattr(access.identity, "principal_id", "") or "").startswith("usr_"):
        raise AccessDenied("Sign in with a user account to schedule a digest")
    return actor_key(access)


def schedule(store, workspace, zone, hour, *, enabled=True, access=None):
    actor = _subscriber(access)
    slug = _workspace(store, workspace, access)
    try:
        ZoneInfo(zone)
    except ZoneInfoNotFoundError:
        raise ValueError("Unknown timezone") from None
    if not 0 <= hour <= 23:
        raise ValueError("Use a local hour from 0 to 23")
    store._db.digest_settings.update_one({"_id": _key(actor, slug)}, {"$set": {
        "zone": zone, "hour": hour, "enabled": enabled, "actor": actor,
        "principal": access.identity.principal_id, "workspace": slug,
        "revision": __import__("uuid").uuid4().hex}}, upsert=True)
    return {"enabled": enabled, "hour": hour, "zone": zone, "channel": "in-app"}


def prepare(store, cfg, access):
    """Create a content-free delivery under a Mongo lease shared by workers."""
    from uuid import uuid4
    stamp = clock()
    day = stamp.astimezone(ZoneInfo(cfg["zone"]))
    if day.hour < cfg["hour"]:
        return False
    key = _key(cfg["actor"], cfg["workspace"], day.date().isoformat(), "in-app", cfg["revision"])
    deliveries = store._db.digest_deliveries
    deliveries.create_index("expires_at", expireAfterSeconds=0)
    try:
        deliveries.insert_one({"_id": key, "actor": cfg["actor"], "workspace": cfg["workspace"],
                               "state": "pending", "attempts": 0, "expires_at": stamp+timedelta(days=30)})
    except DuplicateKeyError:
        pass
    lease = uuid4().hex
    claimed = deliveries.find_one_and_update({
        "_id": key, "state": {"$in": ["pending", "retry", "working"]},
        "attempts": {"$lt": 5}, "$and": [
            {"$or": [{"lease_until": None}, {"lease_until": {"$lte": stamp}}]},
            {"$or": [{"retry_at": None}, {"retry_at": {"$lte": stamp}}]}],
    }, {"$set": {"lease": lease, "lease_until": stamp+timedelta(minutes=2), "state": "working"},
        "$inc": {"attempts": 1}}, return_document=True)
    if not claimed:
        ready = deliveries.find_one({"_id": key, "revision": cfg["revision"],
                                     "state": {"$in": ["ready", "empty", "delivered"]}})
        if ready:
            store._db.digest_settings.update_one(
                {"_id": cfg["_id"], "revision": cfg["revision"]}, {"$max": {"cursor": ready["end"]}})
        return False
    try:
        start = cfg.get("cursor") or stamp-timedelta(days=1)
        result = report(store, cfg["workspace"], access=access, since=start, until=stamp)
        if not store._db.digest_settings.find_one({
            "_id": cfg["_id"], "revision": cfg["revision"], "enabled": True,
        }):
            deliveries.delete_one({"_id": key, "lease": lease})
            return False
        changed = deliveries.update_one({"_id": key, "lease": lease}, {"$set": {
            "state": "ready" if any(result["counts"].values()) else "empty",
            "start": start, "end": stamp, "revision": cfg["revision"]},
            "$unset": {"lease": "", "lease_until": ""}})
        if not changed.matched_count:
            return False
        store._db.digest_settings.update_one({"_id": cfg["_id"], "revision": cfg["revision"]},
                                             {"$max": {"cursor": stamp}})
        return True
    except Exception:
        deliveries.update_one({"_id": key, "lease": lease}, {"$set": {
            "state": "retry", "retry_at": stamp+timedelta(minutes=2**claimed["attempts"])},
            "$unset": {"lease": "", "lease_until": ""}})
        return False


def run_pending(store, resolve):
    """Revalidate live account grants before every background report."""
    from .access import MemoryAccessContext
    prepared = 0
    for cfg in store._db.digest_settings.find({"enabled": True}):
        identity = resolve(cfg.get("principal", ""))
        if not identity:
            store._db.digest_settings.update_one({"_id": cfg["_id"], "revision": cfg["revision"]},
                                                 {"$set": {"enabled": False}})
            continue
        access = MemoryAccessContext(identity)
        try:
            _workspace(store, cfg["workspace"], access)
            prepared += prepare(store, cfg, access)
        except (AccessDenied, ValueError):
            store._db.digest_settings.update_one({"_id": cfg["_id"], "revision": cfg["revision"]},
                                                 {"$set": {"enabled": False}})
    return prepared


def due(store, workspace, *, access=None):
    actor = _subscriber(access)
    slug = _workspace(store, workspace, access)
    cfg = store._db.digest_settings.find_one({"_id": _key(actor, slug), "enabled": True})
    if not cfg:
        return None
    prepare(store, cfg, access)
    deliveries = store._db.digest_deliveries
    row = deliveries.find_one({"actor": actor, "workspace": slug, "state": "ready",
                              "revision": cfg["revision"]}, sort=[("end", 1)])
    if not row:
        return None
    result = report(store, slug, access=access, since=row["start"], until=row["end"])
    if not store._db.digest_settings.find_one({
        "_id": cfg["_id"], "enabled": True, "revision": cfg["revision"],
    }):
        return None
    if not deliveries.update_one({"_id": row["_id"], "state": "ready"},
                                  {"$set": {"state": "delivered"}}).modified_count:
        return None
    return result if any(result["counts"].values()) else None


async def worker(store_factory, resolve, stop, *, interval=60):
    import asyncio
    import logging
    while not stop.is_set():
        try:
            await asyncio.to_thread(lambda: run_pending(store_factory(), resolve))
        except Exception:
            logging.getLogger(__name__).warning("Digest worker unavailable. Retrying next interval.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def status(store, workspace, *, access=None):
    actor = _subscriber(access)
    slug = _workspace(store, workspace, access)
    cfg = store._db.digest_settings.find_one({"_id": _key(actor, slug)})
    if not cfg:
        return {"enabled": False, "channel": "in-app", "deliveries": {}}
    counts = {}
    for row in store._db.digest_deliveries.aggregate([
        {"$match": {"actor": actor, "workspace": slug, "revision": cfg["revision"]}},
        {"$group": {"_id": "$state", "count": {"$sum": 1}}},
    ]):
        counts[row["_id"]] = row["count"]
    return {key: cfg[key] for key in ("enabled", "zone", "hour")} | {
        "channel": "in-app", "deliveries": counts}
