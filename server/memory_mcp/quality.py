"""Versioned decision reviews, replacement edges and permission-filtered reporting."""
import hashlib
import os
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import combinations
from uuid import uuid4

from fastapi import HTTPException, Request
from pymongo.errors import DuplicateKeyError, PyMongoError

from . import organization, schema
from .access import AccessDenied
from .store import Conflict, StoreError, NotFound, _date, _doc_version, _now, _validate_id


def _actor(access):
    if access is None:
        return "local"
    identity = access.identity
    return f"{identity.kind}:{identity.token_id or identity.name}"


def _workspace(store, workspace, access):
    if not isinstance(workspace, str) or not workspace.strip():
        raise ValueError("Choose a workspace")
    filt, slug, _ = store._workspace_filter(workspace, None)
    if not slug:
        raise ValueError("Choose a workspace")
    organization.assert_workspace_writable(store._db, slug)
    return store._access_filter(filt, access, operation_scope="memory:read",
                                project=slug if organization.auth_enabled() else workspace)


def _visible(store, workspace, access, *, active=False):
    filt = _workspace(store, workspace, access)
    if active:
        filt["archived_at"] = None
    rows = {}
    for doc in store._coll.find(filt, {"embedding": 0}):
        try:
            store._assert_access(access, doc)
        except AccessDenied:
            continue
        rows[doc["_id"]] = doc
    return rows


def _ref(doc):
    return {"id": doc["_id"], "version": _doc_version(doc)}


def _preview(doc):
    return {**_ref(doc), "title": doc.get("title"), "excerpt": schema.snippet(doc["content"], 160)}


def _key(rows):
    evidence = sorted(f'{r["_id"]}@{_doc_version(r)}' for r in rows)
    return hashlib.sha256("|".join(evidence).encode()).hexdigest()


def _interval(doc):
    meta = doc.get("metadata") or {}
    start = _date(meta.get("effective_at") or doc.get("updated_at") or doc["created_at"])
    stop = _date(meta["effective_until"]) if meta.get("effective_until") else datetime.max.replace(tzinfo=timezone.utc)
    if stop <= start:
        raise ValueError("Empty effective interval")
    return start, stop


def _norm(value):
    return " ".join(str(value).split()).casefold()


def conflicts(store, workspace, *, access=None):
    rows = _visible(store, workspace, access, active=True)
    enabled = os.getenv("MEMORY_CONFLICT_DETECTION", "1").lower() not in {"0", "false", "off"}
    result = {"enabled": enabled, "items": []}
    if not enabled:
        return result
    groups = defaultdict(list)
    hidden = set(store._db.quality_edges.distinct("source", {"reversed_at": None}))
    for mid, doc in rows.items():
        if doc.get("type") != "decision" or mid in hidden:
            continue
        meta = doc.get("metadata") or {}
        if not (meta.get("component") and meta.get("key")) or meta.get("value") is None:
            continue
        try:
            start, end = _interval(doc)
        except ValueError:
            continue
        group = tuple(_norm(meta.get(k, "")) for k in ("component", "key", "environment"))
        groups[group].append((doc, start, end, _norm(meta["value"])))
    for group, candidates in groups.items():
        for (a, start, end, value), (b, other_start, other_end, other) in combinations(candidates, 2):
            if value == other or max(start, other_start) >= min(end, other_end):
                continue
            key = _key([a, b])
            review = store._db.quality_reviews.find_one_and_update(
                {"_id": key}, {"$setOnInsert": {"state": "pending", "reviewer": None,
                    "reason": "Overlapping decisions with different values",
                    "sources": [_preview(a), _preview(b)], "created_at": _now()}},
                upsert=True, return_document=True)
            if review["state"] in ("pending", "defer"):
                result["items"].append({"id": key, "sources": [_preview(a), _preview(b)],
                                        "key": group[1], "state": review["state"],
                                        "reason": review["reason"]})
    return result


def _checked(store, workspace, access, sources):
    filt = _workspace(store, workspace, access)
    rows = []
    for ref in sources:
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str) or type(ref.get("version")) is not int:
            raise ValueError("Expected source id and version")
        doc = store._coll.find_one({**filt, "_id": _validate_id(ref["id"])})
        if not doc:
            raise AccessDenied("Source unavailable")
        store._assert_access(access, doc)
        store._assert_access(access, doc, operation_scope="memory:write")
        if _doc_version(doc) != ref["version"]:
            raise Conflict("Source changed, preview again")
        rows.append(doc)
    return rows


@contextmanager
def _lease(store):
    # Serialize graph mutations, including opposite-direction concurrent replacements.
    leases = store._db.quality_leases
    token = uuid4().hex
    try:
        leases.update_one({"_id": "review", "until": {"$lt": _now()}},
                          {"$set": {"token": token, "until": _now() + timedelta(minutes=2)}},
                          upsert=True)
    except DuplicateKeyError:
        raise Conflict("Review in progress, retry") from None
    try:
        yield
    finally:
        leases.delete_one({"_id": "review", "token": token})


def _check_graph(store, source, target, action):
    edges = store._db.quality_edges
    existing = edges.find_one({"source": source, "reversed_at": None})
    if action == "reverse":
        if not existing or existing["target"] != target:
            raise Conflict("No such replacement")
        return existing
    if existing:
        raise Conflict("Already replaced")
    seen = {source}
    while True:
        if target in seen:
            raise Conflict("Replacement cycle")
        seen.add(target)
        edge = edges.find_one({"source": target, "reversed_at": None})
        if not edge:
            return None
        target = edge["target"]


def resolve(store, workspace, *, action, sources, reason, confirm=False, effective_at=None,
            content=None, access=None):
    if action not in ("keep_both", "defer", "edit", "merge", "supersede", "reverse"):
        raise ValueError("Unknown action")
    if not isinstance(sources, list) or len(sources) != 2 or type(confirm) is not bool:
        raise ValueError("Supply two sources and a boolean confirmation")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise ValueError("Supply a reason of 1–1000 characters")
    if action == "edit" and (not isinstance(content, str) or not content.strip()):
        raise ValueError("Supply revised content")
    effective = _date(effective_at) if effective_at is not None else _now()
    with _lease(store):
        a, b = _checked(store, workspace, access, sources)
        source, target = a["_id"], b["_id"]
        if source == target:
            raise ValueError("Choose two different sources")
        if action != "reverse" and (a.get("archived_at") or b.get("archived_at")):
            raise Conflict("Source archived")
        key = _key([a, b])
        reviews = store._db.quality_reviews
        prior = reviews.find_one({"_id": key}) or {}
        if prior.get("state", "pending") not in ("pending", "defer", "reverse") and action != "reverse":
            raise Conflict("Already reviewed")
        actor = _actor(access)
        operation = {"action": action, "source": source, "target": target, "actor": actor,
                     "reason": reason, "effective_at": str(effective_at)}
        pending = prior.get("pending")
        if pending and pending["request"] != operation:
            raise Conflict("Finish the earlier review first")
        done = False
        if action in ("supersede", "reverse"):
            # The graph write is authoritative. Reconcile a lost acknowledgement
            # without applying a second edge or silently changing the reviewer.
            if pending:
                field = "operation_id" if action == "supersede" else "reversal_id"
                done = bool(store._db.quality_edges.find_one({field: pending["id"]}))
                effective = _date(pending["effective_at"])
            if not done:
                edge = _check_graph(store, source, target, action)
        result = {"action": action, "sources": [_preview(a), _preview(b)], "confirmed": confirm,
                  "reason": reason}
        if action == "supersede":
            result["effective_at"] = effective.isoformat()
        if action == "edit":
            result["content"] = content
        if not confirm:
            return result
        if action in ("supersede", "reverse") and not pending:
            pending = {"request": operation, "id": uuid4().hex, "effective_at": effective}
            reviews.update_one({"_id": key}, {"$set": {"pending": pending}}, upsert=True)
        stamp = _now()
        review = {"reviewer": actor, "reviewed_at": stamp, "reason": reason,
                  "sources": result["sources"], "state": action}
        if action == "supersede" and not done:
            store._db.quality_edges.insert_one({"source": source, "target": target,
                "operation_id": pending["id"],
                "effective_at": effective, "actor": actor, "reason": reason, "at": stamp,
                "sources": [_ref(a), _ref(b)], "review_id": key})
        elif action == "reverse" and not done:
            changed = store._db.quality_edges.update_one({"_id": edge["_id"], "reversed_at": None},
                {"$set": {"reversed_at": stamp, "reversed_by": actor, "reverse_reason": reason,
                          "reversal_id": pending["id"]}})
            if not changed.matched_count:
                raise Conflict("Replacement changed")
        elif action == "edit":
            store.update(source, content=content, expected_version=_doc_version(a), access=access)
        elif action == "merge":
            store.merge(target, [source], access=access,
                        expected_versions={source: _doc_version(a), target: _doc_version(b)})
        reviews.update_one({"_id": key}, {"$set": review, "$unset": {"pending": ""}}, upsert=True)
        return result


def _versions(store, row, access):
    versions = []
    for snap in store._history.find({"memory_id": row["_id"]}).sort("version", 1):
        try:
            store._assert_access(access, snap)
        except AccessDenied:
            continue
        if snap.get("project") != row.get("project") or not snap.get("updated_at"):
            continue
        versions.append({**snap, "_id": row["_id"]})
    return [*versions, row]


def history(store, workspace, *, as_of, query="", access=None):
    """Effective-time reconstruction. Reversals correct the effective timeline."""
    when = _date(as_of)
    rows = _visible(store, workspace, access)
    hidden = set(store._db.quality_edges.distinct("source", {
        "reversed_at": None, "effective_at": {"$lte": when}}))
    items, gaps = [], []
    for mid, row in rows.items():
        if mid in hidden:
            continue
        versions = _versions(store, row, access)
        if len(versions) != _doc_version(row):
            gaps.append(mid)
            continue
        try:
            candidates = []
            for doc in versions:
                start, stop = _interval(doc)
                if start <= when:
                    candidates.append((start, _doc_version(doc), stop, doc))
            if not candidates:
                continue
            start, _, stop, doc = max(candidates)
            if stop <= when or (doc.get("expires_at") and _date(doc["expires_at"]) <= when):
                continue
        except (ValueError, KeyError):
            gaps.append(mid)
            continue
        text = _norm(f'{doc.get("title")} {doc["content"]}')
        if query and _norm(query) not in text:
            continue
        items.append({**_ref(doc), "content": doc["content"], "title": doc.get("title"),
                      "effective_at": start.isoformat(),
                      "inferred": not bool((doc.get("metadata") or {}).get("effective_at"))})
    items.sort(key=lambda item: (item["effective_at"], item["id"]), reverse=True)
    return {"items": items, "gaps": gaps, "as_of": when.isoformat()}


def timeline(store, workspace, *, skip=0, limit=50, access=None):
    if not 1 <= limit <= 200 or skip < 0:
        raise ValueError("Invalid timeline page")
    rows = _visible(store, workspace, access)
    items = []
    gaps = []
    def add(kind, at, mid, version, **extra):
        items.append(dict(kind=kind, at=_date(at).isoformat(), id=mid, version=version, **extra))
    events = list(store._db.quality_events.find({"memory_id": {"$in": list(rows)}}))
    restored = {(e["memory_id"], e["version"]) for e in events if e["kind"] == "restore"}
    for event in events:
        add(event["kind"], event["at"], event["memory_id"], event["version"])
    for mid, row in rows.items():
        versions = _versions(store, row, access)
        if len(versions) != _doc_version(row):
            gaps.append(mid)
        add("create", row["created_at"], mid, 1)
        for doc in versions:
            version = _doc_version(doc)
            at = doc.get("updated_at") if version > 1 else row["created_at"]
            if version > 1 and (mid, version) not in restored:
                add("edit", at, mid, version)
            if doc.get("type") == "decision":
                meta = doc.get("metadata") or {}
                add("decision", at, mid, version, effective_at=str(meta.get("effective_at") or at),
                    inferred=not bool(meta.get("effective_at")))
    for edge in store._db.quality_edges.find({"source": {"$in": list(rows)}}):
        if edge["target"] not in rows or "at" not in edge:
            continue
        ref = edge["sources"][0]
        add("replacement", edge["at"], ref["id"], ref["version"], sources=edge["sources"],
            effective_at=_date(edge["effective_at"]).isoformat())
        if edge.get("reversed_at"):
            add("reverse", edge["reversed_at"], ref["id"], ref["version"], sources=edge["sources"])
    items.sort(key=lambda e: (e["at"], e["id"], e["version"]), reverse=True)
    return {"items": items[skip:skip + limit], "total": len(items), "gaps": gaps,
            "coverage": "Archive, unarchive and restore events are prospective only."}


def health(store, workspace, *, queue=None, access=None):
    rows = _visible(store, workspace, access, active=True)
    ids = list(rows)
    db = store._db
    used = set(db.context_events.distinct("sources.id", {"sources.id": {"$in": ids}}))
    stale = {(v["memory_id"], v["version"]) for v in db.context_votes.find(
        {"memory_id": {"$in": ids}, "vote": "outdated"})}
    report = conflicts(store, workspace, access=access)
    queues = {name: [] for name in ("missing_embeddings", "overdue", "broken_links",
                                    "unused", "outdated", "unresolved")}
    queues["conflicts"] = report["items"]
    queues["duplicates"] = store.duplicates(access=access, constraint={"_id": {"$in": ids}},
                                             limit=max(len(ids), 1))
    embedded = set(store._coll.distinct("_id", {"_id": {"$in": ids}, "embedding": {"$ne": None}}))
    edges = {e["source"]: e["target"] for e in db.quality_edges.find(
        {"source": {"$in": ids}, "reversed_at": None, "effective_at": {"$lte": _now()}})}
    for mid, row in rows.items():
        if db.quality_dismissals.find_one({"_id": _key([row])}):
            continue
        preview = _preview(row)
        if mid not in embedded:
            queues["missing_embeddings"].append(preview)
        if mid not in used:
            queues["unused"].append(preview)
        if (mid, _doc_version(row)) in stale:
            queues["outdated"].append(preview)
        review = (row.get("metadata") or {}).get("review_at")
        if review:
            try:
                overdue = _date(review) <= _now()
            except ValueError:
                overdue = True
            if overdue:
                queues["overdue"].append(preview)
        if any(link not in rows for link in row.get("related_ids") or []):
            queues["broken_links"].append(preview)
        if mid in edges and edges[mid] not in rows:
            queues["unresolved"].append(preview)
    if queue is not None and queue not in queues:
        raise ValueError("Unknown health queue")
    return {"counts": {k: len(v) for k, v in queues.items()},
            "queues": {queue: queues[queue]} if queue else queues,
            "coverage": "Unused means no retrieval observed since tracking began in retained events.",
            "detector_enabled": report["enabled"]}


def bulk(store, workspace, *, items, confirm=False, access=None):
    if access is not None:
        access.require("memory:write")
    if not isinstance(items, list) or not 1 <= len(items) <= 100 or type(confirm) is not bool:
        raise ValueError("Supply 1–100 items and a boolean confirmation")
    results = []
    for index, item in enumerate(items):
        try:
            row, = _checked(store, workspace, access, [item])
            action = item.get("action")
            mid = row["_id"]
            if action == "schedule":
                meta = {**row.get("metadata", {}), "review_at": _date(item.get("review_at")).isoformat()}
                if confirm:
                    store.update(mid, metadata=meta, expected_version=_doc_version(row), access=access)
            elif action == "reembed":
                if confirm:
                    vec = store._embed(row.get("title"), row["content"])
                    if not vec:
                        raise StoreError("Embeddings unavailable")
                    filt = store._access_filter({"_id": mid, "version": row.get("version")}, access,
                                                operation_scope="memory:write")
                    if not store._coll.update_one(filt, {"$set": {
                            "embedding": vec, "embedding_model": store._cfg.embedding_model}}).matched_count:
                        raise Conflict("Source changed")
            elif action == "dismiss":
                if confirm:
                    store._db.quality_dismissals.update_one({"_id": _key([row])}, {"$set": {
                        "actor": _actor(access), "at": _now()}}, upsert=True)
            else:
                raise ValueError("Unknown action")
            results.append({"index": index, "ok": True, "action": action, "source": _preview(row)})
        except (AccessDenied, StoreError, ValueError, NotFound, PyMongoError):
            results.append({"index": index, "ok": False, "error": "Unavailable, invalid or changed"})
    return {"items": results, "confirmed": confirm, "failed": sum(not r["ok"] for r in results)}


def register(app, store_factory, access_factory):
    reads = {"health": health, "conflicts": conflicts, "history": history, "timeline": timeline}
    writes = {"resolve": resolve, "bulk": bulk}

    def run(request, service, params):
        if service is None:
            raise HTTPException(404)
        try:
            access = access_factory(request)
            if access is None or access.identity is None:
                raise AccessDenied()
            access.require("memory:read")
            if service in writes.values():
                access.require("memory:write")
            return service(store_factory(), access=access, **params)
        except AccessDenied:
            raise HTTPException(403, "Access denied") from None
        except Conflict:
            raise HTTPException(409, "Review changed, preview again") from None
        except (ValueError, TypeError, StoreError, NotFound):
            raise HTTPException(400, "Invalid quality request") from None

    @app.get("/api/quality/{operation}")
    def read(operation: str, request: Request):
        params = dict(request.query_params)
        for key in ("limit", "skip"):
            if key in params:
                try:
                    params[key] = int(params[key])
                except ValueError:
                    raise HTTPException(400, "Invalid pagination") from None
        return run(request, reads.get(operation), params)

    @app.post("/api/quality/{operation}")
    def write(operation: str, request: Request, body: dict):
        return run(request, writes.get(operation), body)
