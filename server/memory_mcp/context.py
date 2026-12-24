"""Read-only, workspace-scoped context assembly for all three transports."""
from datetime import datetime, timezone

from . import organization, retrieval
from .access import AccessDenied, MemoryAccessContext
from .store import MemoryStore, NotFound, StoreError


class ContextInputError(ValueError):
    pass


def _excerpt(body: str, remaining: int) -> str:
    # One token per UTF-8 byte gives a conservative bound for byte-level BPE
    # without fetching a model vocabulary or sending content to a tokenizer.
    encoded = body[:remaining + 1].encode()
    if len(encoded) <= remaining:
        return body
    prefix = encoded[:remaining - 3].decode(errors="ignore")
    paragraph, boundary, _ = prefix.rpartition("\n\n")
    return (paragraph if boundary and paragraph.strip() else prefix).rstrip() + "…"


def build_context(
    store: MemoryStore, task: str, *, workspace: str | None = None,
    project: str | None = None, token_budget: int = 3000,
    access: MemoryAccessContext | None = None, local_selection: bool = False,
    client: str = "cli",
) -> dict:
    reason = "explicit workspace" if workspace is not None else "explicit project"
    if local_selection and access is None and workspace is None and project is None:
        from .workspace_bindings import resolve, BindingError
        try:
            selected = resolve()
        except BindingError as exc:
            raise ContextInputError(str(exc)) from exc
        if selected is None:
            raise ContextInputError("No workspace binding. Specify a workspace or run memory workspace-bind")
        workspace, reason = selected
    task = task.strip()
    workspace = (workspace or "").strip() or None
    project = (project or "").strip() or None
    if not task or len(task) > 4096:
        raise ContextInputError("task must contain 1–4096 characters")
    if bool(workspace) == bool(project):
        raise ContextInputError("Specify exactly one workspace or project")
    if type(token_budget) is not int or not 256 <= token_budget <= 16000:
        raise ContextInputError("token_budget must be an integer from 256 to 16000")
    if access:
        access.require("memory:read")
    slug = store.resolve_workspace_input(workspace, project, allow_unassigned=True)
    if not slug:
        raise ContextInputError("Invalid workspace")
    organization.assert_workspace_writable(store._db, slug)
    active = {"$or": [{"expires_at": None}, {"expires_at": {"$gt": datetime.now(timezone.utc)}}]}
    pins = store.list(current_only=True, workspace=workspace, project=project, limit=40, access=access,
                      constraint={"pinned": True, **active})
    matches = store.search(task, workspace=workspace, project=project, limit=40,
                           mode="hybrid", status="active", access=access,
                           constraint={"pinned": {"$ne": True}, **active})
    baseline = list(matches)
    matches = retrieval.rank(store, matches, access)
    weights = {"critical": 0, "important": 1, "normal": 2}

    def priority(row):
        return weights.get(row.get("importance"), 2), -(row.get("_context_score", row.get("score")) or 0), row["id"]

    # Keep relevance ahead of importance outside a narrow band of search results.
    rows = sorted(pins, key=priority)
    for start in range(0, len(matches), 4):
        rows.extend(sorted(matches[start:start + 4], key=priority))
    pin_reads = 0
    brief = ""
    sources = []
    warnings = []
    seen_ids = set()
    seen_text = set()
    seen_bodies = set()
    truncated = False
    for rank, row in enumerate(rows, 1):
        mid = row["id"]
        if mid in seen_ids:
            continue
        if len(seen_ids) == 8 or token_budget - len(brief.encode()) < 64:
            truncated = True
            break
        is_pin = row.get("pinned", False)
        budget = token_budget // 4 if is_pin else token_budget
        if is_pin:
            if pin_reads >= 3 or budget - len(brief.encode()) < 48:
                truncated = True
                continue
            pin_reads += 1
        seen_ids.add(mid)
        try:
            doc = store.get(mid, access=access)
        except (AccessDenied, NotFound, StoreError):
            if not warnings:
                warnings.append("Some matches were unavailable.")
            continue
        if doc.get("archived_at") or doc["version"] != row["version"]:
            continue
        expiry = doc.get("expires_at")
        if expiry and datetime.fromisoformat(expiry) <= datetime.now(timezone.utc):
            continue
        body = doc["content"].strip()
        if not body or body in seen_bodies:
            continue
        seen_bodies.add(body)
        kind = {"preference": "Project rule", "decision": "Decision"}.get(
            doc.get("type"), "Lesson" if "lesson" in doc.get("tags", []) else "Note"
        )
        title = " ".join((doc.get("title") or "").split())[:80]
        title = title.encode()[:80].decode(errors="ignore")
        header = f"{kind} [{mid} v{doc['version']}] {title}\n"
        prefix = brief + ("\n\n" if brief else "") + header
        remaining = budget - len(prefix.encode())
        if remaining < 8 and is_pin:
            prefix = brief + ("\n\n" if brief else "") + f"[{mid} v{doc['version']}]\n"
            remaining = budget - len(prefix.encode())
        if remaining < 8:
            truncated = True
            continue
        excerpt = _excerpt(body, remaining)
        key = " ".join(excerpt.split())
        if key in seen_text:
            continue
        seen_text.add(key)
        truncated |= excerpt != body
        brief = prefix + excerpt
        sources.append({"id": mid, "version": doc["version"], "rank": rank,
                        "reason": "workspace pin" if is_pin else "task search match",
                        "importance": doc.get("importance", "normal"), "pinned": is_pin,
                        "expires_at": expiry, "kind": kind})
    result = {"selection": {"workspace": slug, "reason": reason},
            "brief": brief, "sources": sources, "token_count": len(brief.encode()),
            "tokenizer": "utf8-bytes", "token_budget": token_budget,
            "truncated": truncated, "warnings": warnings}
    return retrieval.record(store, result, access, client, baseline)
