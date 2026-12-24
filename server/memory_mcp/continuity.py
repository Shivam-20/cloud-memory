"""Actor-bound Markdown checkpoints and public-to-the-workspace memory templates."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import PurePosixPath, PureWindowsPath

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import organization, retrieval, schema
from .access import AccessDenied, memory_write_owner
from .capture import screen
from .context import build_context, _excerpt
from .r2 import R2Conflict
from .store import NotFound, StoreError


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    version: int = Field(ge=1)


class Checkout(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    branch: str | None = None
    commit: str | None = None
    dirty: bool | None = None
    files: list[str] | None = None


class Checkpoint(Checkout):
    session_id: str = Field(min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=128)
    workspace: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    next_action: str = Field(min_length=1)
    completed: list[str] = []
    open_tasks: list[str] = []
    blockers: list[str] = []
    tests: list[str] = []
    sources: list[Source] = Field(default_factory=list, max_length=30)


def _workspace(store, workspace, access, write=False):
    slug = store.resolve_workspace_input(workspace, None)
    if not slug:
        raise ValueError("Choose a workspace")
    if access:
        access.require("memory:read")
        access.assert_filters(project=slug)
        if write:
            access.require("memory:write")
    organization.assert_workspace_writable(store._db, slug)
    return slug


def _check_sources(store, refs, slug, access):
    changed = []
    for ref in refs:
        try:
            doc = store.get(ref["id"], include_content=False, access=access)
        except (StoreError, NotFound, AccessDenied):
            raise AccessDenied("Checkpoint source unavailable") from None
        if (doc.get("archived_at") or store.resolve_workspace_input(
                doc.get("workspace_slug"), doc.get("project")) != slug or
                (doc.get("expires_at") and datetime.fromisoformat(doc["expires_at"]) <= retrieval.now())):
            raise AccessDenied("Checkpoint source unavailable")
        if doc["version"] != ref["version"]:
            changed.append(ref["id"])
    return changed


def _markdown(data):
    parts = ["# " + data["objective"], "Next action: " + data["next_action"]]
    for key in ("completed", "open_tasks", "blockers", "tests", "files"):
        if data.get(key):
            parts.append("## " + key.replace("_", " ").title() + "\n" +
                         "\n".join("- " + v for v in data[key]))
    for key in ("branch", "commit", "dirty"):
        if data[key] is not None:
            parts.append(f"{key}: {data[key]}")
    return "\n\n".join(parts)


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def save(store, data, *, access=None, preview=False):
    try:
        values = Checkpoint.model_validate(data).model_dump()
    except ValidationError:
        raise ValueError("Invalid checkpoint fields or missing objective, next action, session or request ID") from None
    for path in values["files"] or []:
        if not path or PurePosixPath(path).is_absolute() or PureWindowsPath(path).anchor or ".." in PureWindowsPath(path).parts:
            raise ValueError("Only repository-relative paths are allowed")
    if len(json.dumps(values)) > 64000:
        raise ValueError("Checkpoint too large")
    body = _markdown(values)
    warnings = screen(body) + screen(json.dumps(values, ensure_ascii=False))
    workspace = _workspace(store, values["workspace"], access, True)
    actor = retrieval.actor_key(access)
    if _check_sources(store, values["sources"], workspace, access):
        raise ValueError("Refresh stale sources")
    if preview:
        return {"audience": "Same signed-in principal only", "preview": body, "warnings": warnings}
    collection = store._db.handoffs
    collection.create_index([("actor", 1), ("workspace", 1), ("session_id", 1), ("sequence", -1)])
    session = values["session_id"]
    key = _key(actor, session, values["request_id"])
    digest = _key(values)
    row = collection.find_one({"_id": key})
    if not row:
        counter = store._db.handoff_sequences.find_one_and_update(
            {"_id": _key(actor, workspace, session)}, {"$inc": {"sequence": 1}},
            upsert=True, return_document=ReturnDocument.AFTER)
        row = {"_id": key, "digest": digest, "actor": actor, "workspace": workspace,
               "session_id": session, "sequence": counter["sequence"], "schema_version": 1,
               "created_at": retrieval.now(), "state": "pending", "sources": values["sources"],
               "checkout": {k: values[k] for k in Checkout.model_fields}}
        try:
            collection.insert_one(row)
        except DuplicateKeyError:
            row = collection.find_one({"_id": key})
    if row["digest"] != digest:
        raise ValueError("Request ID already used with different content")
    path = f"handoffs/{key}.md"
    if row["state"] == "pending":
        md = schema.render_markdown({"id": key, "project": workspace, "type": "task"}, body)
        try:
            store._r2.put_md(path, md, if_none_match="*")
        except R2Conflict:
            if store._r2.get_md(path) != md:
                raise ValueError("Checkpoint conflict") from None
        collection.update_one({"_id": key, "state": "pending"}, {"$set": {"state": "open"}})
    return {"id": key, "sequence": row["sequence"], "workspace": workspace, "warnings": warnings}


def _find(store, checkpoint_id, access, write=False):
    row = store._db.handoffs.find_one({"_id": checkpoint_id, "actor": retrieval.actor_key(access),
                                        "state": {"$in": ["open", "complete"]}})
    if not row:
        raise AccessDenied("Checkpoint unavailable")
    slug = _workspace(store, row["workspace"], access, write)
    return row, _check_sources(store, row["sources"], slug, access)


def sessions(store, workspace, *, access=None):
    slug = _workspace(store, workspace, access)
    query = {"workspace": slug, "actor": retrieval.actor_key(access), "state": {"$ne": "pending"}}
    latest = {}
    for row in store._db.handoffs.find(query).sort("sequence", -1):
        latest.setdefault(row["session_id"], row)
    result = []
    for row in latest.values():
        if row["state"] != "open":
            continue
        try:
            _check_sources(store, row["sources"], slug, access)
        except AccessDenied:
            continue
        result.append({"id": row["_id"], "session_id": row["session_id"],
                       "sequence": row["sequence"], "created_at": row["created_at"].isoformat()})
    return {"sessions": sorted(result, key=lambda v: v["created_at"], reverse=True)}


def complete(store, checkpoint_id, *, access=None):
    _find(store, checkpoint_id, access, True)
    store._db.handoffs.update_one({"_id": checkpoint_id}, {"$set": {"state": "complete"}})
    return {"id": checkpoint_id, "state": "complete", "suggested_template": "lesson"}


def resume(store, checkpoint_id, *, current=None, token_budget=3000, access=None, client="cli"):
    if not 768 <= token_budget <= 16000:
        raise ValueError("Resume budget must be 768–16000")
    row, changed = _find(store, checkpoint_id, access)
    _, body = schema.parse_markdown(store._r2.get_md(f"handoffs/{checkpoint_id}.md"))
    checkout = row["checkout"]
    warnings = ["Rerun saved checks before relying on their outcomes."]
    if current is None:
        warnings.append("Checkout not verified.")
    else:
        report = Checkout.model_validate(current).model_dump()
        for k in ("branch", "commit"):
            if checkout[k] and checkout[k] != report[k]:
                warnings.append(f"Changed or unknown {k}.")
        if report["files"] is not None:
            for path in sorted(set(checkout["files"] or []) - set(report["files"])):
                warnings.append("Missing file: " + path)
    if checkout["dirty"]:
        warnings.append("Saved checkout was dirty. Local changes may be unavailable.")
    checkpoint = _excerpt(body.strip(), token_budget // 2)
    context = build_context(store, body.splitlines()[0].lstrip("# ")[:512],
                            workspace=row["workspace"], access=access, client=client,
                            token_budget=token_budget - len(checkpoint.encode()) - 2)
    brief = checkpoint + "\n\n" + context["brief"]
    return {**context, "brief": brief, "token_count": len(brief.encode()),
            "truncated": context["truncated"] or checkpoint != body.strip(),
            "warnings": warnings + context["warnings"], "changed_sources": changed,
            "state": row["state"]}


TEMPLATES = {
    "decision": ["component", "key", "value", "rationale", "alternatives", "effective_at"],
    "lesson": ["symptom", "cause", "fix", "verification", "prevention"],
    "preference": ["rule", "reason"],
    "meeting": ["date", "participants", "notes", "actions"],
    "onboarding": ["setup", "conventions", "architecture", "pitfalls"],
}


def record(store, workspace, template, fields, *, access=None, preview=False):
    slug = _workspace(store, workspace, access, True)
    required = TEMPLATES.get(template)
    if not required or any(not fields.get(k, "").strip() for k in required):
        raise ValueError("Unknown template or missing required fields")
    if set(fields) - set(required) - {"environment", "review_at", "effective_until", "evidence"}:
        raise ValueError("Unknown template fields")
    for k in ("effective_at", "review_at", "effective_until", "date"):
        if fields.get(k):
            datetime.fromisoformat(fields[k].replace("Z", "+00:00"))
    body = "\n\n".join("## " + k.replace("_", " ").title() + "\n" + v
                       for k, v in fields.items() if k != "evidence")
    screen(body)
    if preview:
        return {"preview": body, "workspace": slug}
    evidence = fields.get("evidence", "").split()
    for mid in evidence:
        doc = store.get(mid, include_content=False, access=access)
        if store.resolve_workspace_input(doc.get("workspace_slug"), doc.get("project")) != slug:
            raise ValueError("Evidence must be in this workspace")
    index = {k: fields[k] for k in ("component", "key", "value", "environment", "effective_at",
                                    "effective_until", "review_at") if k in fields}
    created = store.store(content=body, title=fields[required[0]][:100], workspace=slug,
                          type=template if template in ("decision", "preference") else "note",
                          tags=[template], metadata={"template": template, "schema_version": 1, **index},
                          owner=memory_write_owner(access.identity if access else None), access=access)
    if evidence:
        # Do not include raw IDs in portable Markdown or unfiltered search previews.
        store._db.record_evidence.insert_one({
            "_id": created["id"], "created_at": store._require(created["id"])["created_at"],
            "targets": list(dict.fromkeys(evidence)),
        })
    return created


def onboard(store, workspace, *, token_budget=3000, access=None, client="cli"):
    slug = _workspace(store, workspace, access)
    if not 256 <= token_budget <= 16000:
        raise ValueError("Invalid budget")
    labels = {"onboarding": "Setup", "preference": "Conventions", "decision": "Architecture",
              "lesson": "Pitfalls", "task": "Current work"}
    rows = store.list(workspace=slug, access=access, current_only=True, limit=100,
                      constraint={"$or": [{"expires_at": None}, {"expires_at": {"$gt": retrieval.now()}}]})
    selected = {}
    for row in rows:
        kind = (row.get("metadata") or {}).get("template") or row["type"]
        if kind in labels:
            selected.setdefault(kind, row)
    brief, sources = "", []
    for kind, label in labels.items():
        if kind not in selected:
            continue
        row = selected[kind]
        doc = store.get(row["id"], access=access)
        if doc["version"] != row["version"] or doc.get("archived_at"):
            continue
        header = f"## {label} [{doc['id']} v{doc['version']}]\n"
        available = token_budget - len(brief.encode()) - len(header.encode()) - 2
        if available < 8:
            break
        brief += header + _excerpt(doc["content"], min(available, max(120, token_budget // len(selected)))) + "\n\n"
        sources.append({"id": doc["id"], "version": doc["version"], "section": label})
    result = {"brief": brief, "sources": sources, "warnings": [], "token_count": len(brief.encode()),
              "selection": {"workspace": slug}, "missing": [v for v in labels.values()
                                                           if v not in {s["section"] for s in sources}]}
    return retrieval.record(store, result, access, client, [], "onboard")
