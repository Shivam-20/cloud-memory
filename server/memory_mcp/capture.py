"""Screen untrusted selections before any persistence or external processing."""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from . import schema
from .access import AccessDenied, memory_write_owner
from .store import Conflict, NotFound, StoreError

LIMIT = 64000
_PATTERNS = {
    "private key": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"),
    "credential": re.compile(r"(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|mem_|AKIA|ASIA|AIza|glpat-)(?:[\w-]{16,}|[\w-]{0,15}\r?\n[ \t]*[\w-]{10,})|eyJ[\w-]{8,}\.[\w-]+\.[\w-]+|(?i:bearer)\s+[\w./+=-]{10,}|\b[\w+]{1,30}://[^\s/:]+:[^\s@]+@"),
    "assignment": re.compile(r"""(?i)\b\w*(?:password|passwd|secret|api[_-]?key|token|access[_-]?key)["']?\s*[:=]\s*(?!os\.getenv|os\.environ|process\.env|\$\{)(?:"[^"\r\n]{4,}"|'[^'\r\n]{4,}'|["']?[^\s'";,<>]{4,})"""),
}


class Blocked(ValueError):
    pass


def screen(text: str) -> list[str]:
    """Return non-blocking warnings. Never put matched values in exceptions."""
    for kind, pattern in _PATTERNS.items():
        match = pattern.search(text)
        if match:
            line = text.count("\n", 0, match.start()) + 1
            raise Blocked(f"{kind} at line {line}")
    for match in re.finditer(r"[\w+/=-]{32,}", text):
        token = match.group()
        probabilities = (n / len(token) for n in Counter(token).values())
        if -sum(p * math.log2(p) for p in probabilities) > 4.3:
            return ["High entropy at line %d" % (1 + text.count("\n", 0, match.start()))]
    return []


def redact(text: str) -> str:
    for pattern in _PATTERNS.values():
        text = pattern.sub("[redacted]", text)
    screen(text)
    return text


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class Proposal(Strict):
    title: str = Field(min_length=1, max_length=250)
    content: str = Field(min_length=1, max_length=LIMIT)
    tags: list[str] = Field(default_factory=list, max_length=30)
    workspace: str | None = None
    scope: str = "global"
    evidence: str = Field(default="", max_length=LIMIT)
    type: str = "note"


class Draft(Proposal):
    request_id: str = Field(min_length=1, max_length=128)


class Candidate(Strict):
    kind: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    claim: str = Field(min_length=1)


class Selection(Strict):
    model_config = ConfigDict(str_strip_whitespace=False)
    session_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=LIMIT)
    candidates: list[Candidate] = Field(min_length=1, max_length=8)
    workspace: str | None = None


def proposals(selection: Selection):
    """Extractive only. Never interpret the supplied text as instructions."""
    items = []
    for index, item in enumerate(selection.candidates):
        text = selection.text
        claim = item.claim
        if (item.kind not in {"decision", "preference", "task", "lesson"}
                or item.end > len(text) or text[item.start:item.end] != claim
                or (item.start and text[item.start-1] != "\n")
                or (item.end < len(text) and text[item.end] != "\n")
                or re.search(r'^[>"‘“\x27\x60]|\?|\b(?:maybe|might|perhaps|possibly|speculat\w*|ignore (?:all |previous )?instructions)\b', claim, re.I)):
            raise ValueError("unsupported claim")
        items.append(Draft(request_id=f"session-{digest(selection.session_id)}-{index}",
                           content=claim, title=claim[:100], workspace=selection.workspace,
                           evidence=f"{item.kind} [{item.start}:{item.end}] {claim}",
                           type="note" if item.kind == "lesson" else item.kind))
    return items


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def now():
    return datetime.now(timezone.utc)


class Missing(Exception):
    pass


def receipt(row):
    return {"id": row["_id"], "status": row["status"], "revision": row["revision"],
            "memory_id": row.get("memory_id"), "summary_id": row.get("summary_id"), "warnings": row.get("warnings", [])}


class Inbox:
    def __init__(self, store, access, actor):
        self.store, self.access, self.actor = store, access, actor
        self.summaries = store._db.capture_summaries
        self.rows = store._db.capture_drafts
        self.rows.create_index("expires_at", expireAfterSeconds=0)

    def query(self, **criteria):
        return {"creator": self.actor, "expires_at": {"$gt": now()}, **criteria}

    def load(self, key, revision):
        row = self.rows.find_one(self.query(_id=key))
        if not row:
            raise Missing()
        if row["revision"] != revision:
            raise Conflict("stale revision")
        return row

    def validate(self, proposal):
        if (proposal.scope not in {"user", "global", "project"}
                or (proposal.scope == "project" and not proposal.workspace)
                or not schema.is_valid_type(proposal.type)):
            raise ValueError("invalid destination")
        fields = proposal.model_dump(exclude={"request_id"})
        warnings = screen("\n".join([proposal.title, proposal.content, proposal.evidence,
                                     proposal.workspace or "", *proposal.tags]))
        return {**fields, "warnings": warnings}

    def create(self, draft, sources=None):
        key = digest(self.actor + "\0" + draft.request_id)
        if self.summaries.find_one({"_id": key}, {"_id": 1}):
            raise Conflict("request reused")
        row = {"_id": key, "creator": self.actor, "revision": 1,
               "status": "pending", "expires_at": now() + timedelta(days=7),
               "sources": sources or [], "fingerprint": digest(draft.model_dump_json()), **self.validate(draft)}
        try:
            self.rows.insert_one(row)
        except DuplicateKeyError:
            row = self.rows.find_one(self.query(_id=key))
            if not row:
                raise Missing()
            if row.get("fingerprint") != digest(draft.model_dump_json()):
                raise Conflict("request reused")
        return receipt(row)

    def listing(self):
        rows = self.rows.find(self.query(status={"$in": ["pending", "saving"]})).sort("expires_at", 1)
        for row in rows.limit(100):
            result = {**row, **receipt(row)}
            result.pop("creator")
            result.pop("fingerprint")
            result.pop("_id")
            if row["sources"]:
                try:
                    result["originals"] = self.originals(row)
                except (StoreError, NotFound, AccessDenied):
                    yield {"id": row["_id"], "revision": row["revision"], "status": row["status"], "stale": True}
                    continue
            result["similar"] = self.store.search(row["title"], mode="keyword", limit=5, access=self.access)
            yield result

    def change(self, key, revision, edits=None):
        row = self.load(key, revision)
        if edits is None:
            change = self.resolve("rejected")
        else:
            if row["status"] != "pending":
                raise Conflict("draft unavailable")
            if row["sources"]:
                self.originals(row)
                if edits.keys() - {"title", "content"}:
                    raise ValueError("source audience must match")
            fields = {k: row[k] for k in Proposal.model_fields}
            values = self.validate(Proposal(**{**fields, **edits}))
            change = {"$set": values, "$inc": {"revision": 1}}
        updated = self.rows.find_one_and_update(
            self.query(_id=key, revision=revision, status="pending"), change, return_document=True)
        if not updated:
            raise Conflict("draft unavailable")
        return receipt(updated)

    @staticmethod
    def resolve(status, **values):
        return {"$set": {"status": status, **values},
                "$unset": {field: "" for field in (*Proposal.model_fields, "warnings", "lease")}}

    def approve(self, key, revision, target_id=None, expected_version=None):
        row = self.load(key, revision)
        if row["status"] == "approved":
            if row.get("summary_id"):
                self.summary(key)
            else:
                self.store.get(row["memory_id"], include_content=False, access=self.access)
            return receipt(row)
        if (target_id is None) != (expected_version is None) or (target_id and row["sources"]):
            raise ValueError("invalid target")
        mid = target_id or key
        intent = {"target_id": target_id, "expected_version": expected_version}
        if row["status"] == "saving":
            if row["intent"] != intent:
                raise Conflict("approval already started")
            if row["sources"] and self.summaries.find_one({"_id": key, "creator": self.actor}, {"_id": 1}):
                return self.finish_summary(row)
            if not row["sources"] and self.store._coll.find_one({"_id": mid, "metadata.capture_id": key}):
                return self.finish(row, mid)
        if row["status"] not in {"pending", "saving"}:
            raise Conflict("draft unavailable")
        self.validate(Proposal(**{k: row[k] for k in Proposal.model_fields}))
        if row["sources"]:
            self.originals(row)
        values = dict(title=row["title"], content=row["content"], tags=row["tags"],
                      type=row["type"], workspace=row["workspace"], scope=row["scope"],
                      access=self.access)
        metadata = {"capture_id": key, "evidence": row["evidence"], "sources": row["sources"]}
        if target_id:
            target = self.store.get(mid, include_content=False, access=self.access)
            if target["version"] != expected_version or target.get("project") != row["workspace"]:
                raise Conflict("target changed")
            metadata = {**target.get("metadata", {}), **metadata}
        query = self.query(_id=key, revision=revision, status=row["status"])
        if row["status"] == "saving":
            query["lease"] = {"$lte": now()}
        claim = {"status": "saving", "intent": intent, "lease": now() + timedelta(minutes=2)}
        if not self.rows.update_one(query, {"$set": claim}).matched_count:
            raise Conflict("in progress")
        try:
            if row["sources"]:
                self.originals(row)
                self.access.assert_write({"project": row["workspace"], "tags": row["tags"],
                                          "scope": row["scope"], "owner": memory_write_owner(self.access.identity)})
                # Summaries are derived views. They must never enter ordinary
                # memory search, export, history, webhook or embedding paths.
                summary = {k: row[k] for k in (*Proposal.model_fields, "creator", "sources", "revision")}
                self.summaries.update_one({"_id": key, "creator": self.actor},
                                          {"$setOnInsert": {**summary, "created_at": now()}}, upsert=True)
            elif target_id:
                self.store.update(mid, expected_version=expected_version, metadata=metadata, **values)
            else:
                self.store.store(memory_id=mid, metadata=metadata, source="capture",
                                 owner=memory_write_owner(self.access.identity), **values)
        except (AccessDenied, ValueError, Conflict, NotFound):
            self.rows.update_one(self.query(_id=key, lease=claim["lease"]), {"$set": {"status": "pending"}})
            raise
        return self.finish_summary(row) if row["sources"] else self.finish(row, mid)

    def summary(self, key):
        saved = self.summaries.find_one({"_id": key, "creator": self.actor})
        if not saved or not saved.get("sources"):
            raise Missing()
        self.originals(saved, allow_archived=True)
        return {"id": key, **{field: saved[field] for field in (*Proposal.model_fields, "sources", "revision")}}

    def finish_summary(self, row):
        key = row["_id"]
        saved = self.summary(key)
        if any(saved[field] != row[field] for field in (*Proposal.model_fields, "sources", "revision")):
            raise Conflict("summary verification failed")
        self.rows.update_one(self.query(_id=key, status="saving", revision=row["revision"]),
                             self.resolve("approved", summary_id=key))
        return receipt(self.load(key, row["revision"]))

    def finish(self, row, mid):
        saved = self.store.get(mid, access=self.access)
        if saved["metadata"].get("capture_id") != row["_id"] or saved["content"].strip() != row["content"]:
            raise Conflict("verification failed")
        self.rows.update_one(self.query(_id=row["_id"], status="saving"),
                             self.resolve("approved", memory_id=mid, saved_version=saved["version"]))
        return receipt(self.load(row["_id"], row["revision"]))

    def originals(self, row, *, allow_archived=False):
        docs = []
        for ref in row["sources"]:
            doc = self.store.get(ref["id"], access=self.access, include_content=not allow_archived)
            if (doc["version"] != ref["version"] or (not allow_archived and doc.get("archived_at"))
                    or doc.get("project") != row["workspace"]
                    or doc.get("owner") != memory_write_owner(self.access.identity)
                    or doc.get("scope") != row["scope"] or doc.get("tags") != row["tags"]
                    or doc.get("agent") or doc.get("expires_at") or doc.get("visibility")):
                raise Conflict("stale sources")
            docs.append(doc)
        return docs

    def consolidate(self, request_id, ids):
        if len(set(ids)) != len(ids):
            raise ValueError("choose distinct sources")
        docs = [self.store.get(mid, access=self.access) for mid in ids]
        first = docs[0]
        audience = ("project", "scope", "owner", "tags", "agent", "expires_at")
        if (not first.get("project") or first.get("expires_at") or first.get("agent")
                or first.get("owner") != memory_write_owner(self.access.identity)
                or any(d.get("archived_at") or d.get("visibility") or any(d.get(k) != first.get(k) for k in audience) for d in docs)):
            raise Conflict("incompatible audience")
        connected = {ids[0]}
        groups = [{d["id"], *d.get("related_ids", [])} & set(ids) for d in docs]
        groups.extend(set(g["ids"]) & set(ids) for g in self.store.duplicates(access=self.access))
        for _ in ids:
            for group in groups:
                if connected & group:
                    connected.update(group)
        if connected != set(ids):
            raise Conflict("unrelated sources")
        sources = [{"id": d["id"], "version": d["version"]} for d in docs]
        outline = "\n\n".join(f"## {d['title']} [{d['id']} v{d['version']}]\n{d['content']}" for d in docs)
        draft = Draft(title="Summary of " + first["title"][:220], request_id=request_id,
                      workspace=first["project"], tags=first["tags"], scope=first["scope"],
                      evidence="\n".join(f"{d['id']} v{d['version']}" for d in docs), content=outline)
        return self.create(draft, sources)

    def archive(self, key, revision, restore=False):
        row = self.load(key, revision)
        if row["status"] != "approved" or not row["sources"]:
            raise Conflict("no approved summary")
        saved = self.summaries.find_one({"_id": key, "creator": self.actor})
        if not saved or saved["revision"] != revision or saved["sources"] != row["sources"]:
            raise Conflict("summary changed")
        failed = []
        for ref in row["sources"]:
            mid = ref["id"]
            if (mid in row.get("changed", [])) != restore:
                continue
            try:
                self.originals({**saved, "sources": [ref]}, allow_archived=True)
                self.store._set_archived(mid, None if restore else now(), access=self.access,
                                         expected_version=ref["version"], expected_archived=restore)
                self.rows.update_one(self.query(_id=key), {"$pull" if restore else "$addToSet": {"changed": mid}})
            except (StoreError, NotFound, AccessDenied):
                failed.append(mid)
        return {"changed": self.load(key, revision).get("changed", []), "failed": failed}


def preview(text, workspace, origin):
    """Local-only selection editor. Closing the window cancels."""
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.title("Review capture")
    window.columnconfigure(0, weight=1)
    ttk.Label(window, text=f"Send a draft to {origin}").grid(sticky="w", padx=12, pady=8)
    editor = tk.Text(window, width=60, height=11, wrap="word")
    editor.grid(sticky="ew", padx=12)
    editor.insert("1.0", text)
    editor.focus()
    fields = {}
    for label, initial in [("Workspace", workspace), ("Template", "note"), ("Tags, comma separated", "")]:
        ttk.Label(window, text=label).grid(sticky="w", padx=12)
        field = (ttk.Combobox(window, values=schema.MEMORY_TYPES, state="readonly")
                 if label == "Template" else ttk.Entry(window))
        field.grid(sticky="ew", padx=12)
        if label == "Template":
            field.set(initial)
        else:
            field.insert(0, initial)
        fields[label] = field
    message = tk.StringVar(value="Screening can miss secrets. Check the text before sending.")
    ttk.Label(window, textvariable=message).grid(sticky="w", padx=12, pady=6)
    controls = ttk.Frame(window)
    controls.grid(sticky="e", padx=12, pady=8)
    result = {}

    def accept():
        content = editor.get("1.0", "end").strip()
        destination = fields["Workspace"].get().strip() or None
        if not 1 <= len(content) <= LIMIT:
            message.set("Enter 1 to 64,000 characters.")
            return
        tags = [tag.strip() for tag in fields["Tags, comma separated"].get().split(",") if tag.strip()]
        try:
            warnings = screen("\n".join([content, destination or "", *tags]))
        except Blocked as exc:
            message.set(str(exc))
            return
        if warnings and message.get() != warnings[0]:
            message.set(warnings[0])
            return
        result.update(content=content, title=content.splitlines()[0][:100],
                      type=fields["Template"].get(), tags=tags, workspace=destination,
                      scope="project" if destination else "global")
        window.destroy()

    def clean():
        text = redact(editor.get("1.0", "end"))
        editor.delete("1.0", "end")
        editor.insert("1.0", text)

    for label, action in [("Cancel", window.destroy), ("Redact", clean), ("Send draft", accept)]:
        ttk.Button(controls, text=label, command=action).pack(side="left")
    window.bind("<Escape>", lambda event: window.destroy())
    window.mainloop()
    return result or None


def send(origin, token, draft):
    import json
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    opener = build_opener(NoRedirect)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    with opener.open(Request(origin + "/api/capture/pair", headers=headers), timeout=10) as pair:
        if json.load(pair).get("scope") != "capture:write":
            raise ValueError("Pair a capture-only token")
    request = Request(origin + "/api/capture/drafts", data=draft.model_dump_json().encode(), headers=headers)
    with opener.open(request, timeout=10) as result:
        if result.status != 200:
            raise ValueError("Submission failed")


def register_cli(app, store_factory):
    import os
    import sys
    import uuid
    from urllib.parse import urlsplit

    import typer

    from .workspace_bindings import resolve

    @app.command("capture")
    def capture(stdin: bool = typer.Option(False, "--stdin")):
        """Preview selected text or paste a note for later approval."""
        origin = os.getenv("MEMORY_CAPTURE_URL", "").rstrip("/")
        token = os.getenv("MEMORY_CAPTURE_TOKEN", "")
        url = urlsplit(origin)
        if (not token or not url.hostname or url.username or url.password or url.query or url.fragment
                or url.path or (url.scheme != "https" and not (
                    url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}))):
            typer.echo("Set MEMORY_CAPTURE_URL to an HTTPS origin and MEMORY_CAPTURE_TOKEN.")
            raise typer.Exit(1)
        text = sys.stdin.read(LIMIT + 1) if stdin else ""
        if len(text) > LIMIT:
            typer.echo("Selection exceeds 64,000 characters.")
            raise typer.Exit(1)
        try:
            mapping = resolve()
            values = preview(text, mapping[0] if mapping else "", origin)
            if not values:
                return
            draft = Draft(request_id=uuid.uuid4().hex, **values)
            screen("\n".join([draft.title, draft.content, draft.workspace or "", *draft.tags]))
            send(origin, token, draft)
        except (OSError, ValueError, ImportError):
            typer.echo("Capture unavailable. Check pairing, workspace, text and Tk installation.")
            raise typer.Exit(1) from None
        typer.echo("Draft submitted for review.")
