"""Isolated collaboration pilot. Legacy readers never receive these documents."""
from __future__ import annotations

from copy import deepcopy
from functools import wraps
from threading import Lock
import hashlib
import os
import secrets
import time
from typing import Callable
from uuid import uuid4

from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from . import organization
from .store import NotFound
from .access import (
    AccessDenied, MemoryAccessContext, PROTECTED_SCOPES, collaboration_principal,
    memory_write_owner, protected_denial,
)


PROTECTED_PROTOCOL = 1


class Conflict(Exception):
    """The caller must refresh its resource, invitation or preview."""


def enabled():
    return os.getenv("MEMORY_COLLABORATION") == "1" and organization.auth_enabled()


def _check(condition):
    if not condition:
        raise AccessDenied("Protected resource unavailable")


def _digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


_HINTS = {
    "identity": "Use an active account or API token.",
    "membership": "Invite the principal and have them accept.",
    "credential": "Review operation, ownership, workspace, tag and scope restrictions.",
    "role": "An editor grant is required.",
    "personal": "Only the creator may preview and share this record.",
    "visibility": "Select a personal record.",
    "archived": "Archived records are excluded from search.",
}


# The test store does not implement sessions. Real clients always use Mongo
# transactions, including when the server cannot support them (fail closed).
_fixture_lock = Lock()


def _serialized(method):
    @wraps(method)
    def run(self, access, *args, **kwargs):
        _check(enabled() and access and access.identity)
        principal = collaboration_principal(access.identity)
        _check(principal)

        def apply(session):
            if session is not None:
                # Force a write conflict with concurrent membership operations
                # and workspace administration. A snapshot read alone permits
                # write skew when changing two different collections.
                fence = uuid4().hex
                workspace = self.db.workspaces.update_one(
                    {"slug": self.workspace, "status": "active"},
                    {"$set": {"_collaboration_fence": fence}}, session=session)
                _check(workspace.matched_count)
                if not principal.startswith("bootstrap:"):
                    if principal.startswith("token:"):
                        source = self.db.api_tokens
                        binding = {"_id": principal[6:]}
                    else:
                        source = self.db.users
                        binding = {"principal_id": principal}
                    result = source.update_one(binding, {"$set": {"_collaboration_fence": fence}},
                                               session=session)
                    _check(result.matched_count)
            before = deepcopy(self._active(principal))
            result = method(self, access, *args, **kwargs, _session=session)
            _check(enabled() and before == self._active(principal))
            if session is not None:
                # Keep random lock values out of workspace metadata, backups
                # and user documents. The locks persist until commit.
                clear = {"$unset": {"_collaboration_fence": ""}}
                self.db.workspaces.update_one({"slug": self.workspace}, clear, session=session)
                if not principal.startswith("bootstrap:"):
                    source.update_one(binding, clear, session=session)
            return result

        if type(self.db.client).__module__.startswith("mongomock."):
            with _fixture_lock:
                return apply(None)
        with self.db.client.start_session() as session:
            return session.with_transaction(
                apply, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
    return run


class Collaboration:
    """One workspace per request. Resolve identities from current credentials."""

    def __init__(self, db, workspace: str, resolve: Callable, *, legacy_store=None):
        self.legacy_store = legacy_store
        self.db = db
        self.workspace = workspace
        self.resolve = resolve
        self.groups = db["collaboration_groups"]
        self.records = db["collaboration_records"]

    def _active(self, principal, *, manage=False):
        current = self.resolve(principal) if principal else None
        if not current or collaboration_principal(current) != principal:
            return None
        if manage and not current.has_scope("workspace:manage"):
            return None
        if current.workspace_access == "all" or (
            current.workspace_access == "selected" and self.workspace in current.allowed_workspaces
        ):
            return current
        return None

    def _group(self, access, session, *, bootstrap=False):
        _check(enabled() and access and access.identity)
        access.assert_filters(project=self.workspace)
        workspace = self.db.workspaces.find_one({"slug": self.workspace, "status": "active"}, session=session)
        _check(workspace and not workspace.get("archived_at"))
        if bootstrap:
            _check(access.identity.kind == "admin" and collaboration_principal(access.identity))
            return {"_id": workspace["_id"], "members": {}, "pending": {}, "revision": 1}
        principal = collaboration_principal(access.identity)
        current = self._active(principal)
        _check(current)
        # Never widen a delegated scope or keep a grant revoked after auth.
        for field in ("memory_access", "workspace_access", "allowed_workspaces", "scope_acl",
                      "allowed_projects", "allowed_tags", "allowed_tag_slugs", "allowed_memory_scopes"):
            _check(getattr(current, field) == getattr(access.identity, field))
        _check(all(current.has_scope(scope) for scope in access.identity.scopes))
        _check(all(current.has_scope(scope) for scope in access.identity.permissions))
        _check(access.identity.kind != "admin" or current.kind == "admin")
        group = self.groups.find_one({"_id": workspace["_id"]}, session=session)
        _check(group)
        return group

    def _manager(self, access, group):
        access.require("workspace:manage")
        principal = collaboration_principal(access.identity)
        _check(group["members"].get(principal) == "manager" and self._active(principal, manage=True))

    @_serialized
    def membership(self, access, action, principal, role=None, *, _session):
        group = self._group(access, _session, bootstrap=action == "bootstrap")
        members, pending = group["members"], group["pending"]
        _check(principal and "." not in principal and "$" not in principal)
        if action == "bootstrap":
            _check(self._active(principal, manage=True))
            members[principal] = "manager"
            try:
                self.groups.insert_one(group, session=_session)
            except DuplicateKeyError as exc:
                raise Conflict("Already initialized") from exc
            return
        if action == "accept":
            access.require("memory:read")
            _check(principal == collaboration_principal(access.identity) and principal in pending)
            _check(self._active(principal, manage=pending[principal] == "manager"))
            members[principal] = pending.pop(principal)
        else:
            self._manager(access, group)
            if action == "invite":
                _check(role in {"viewer", "editor", "manager"} and principal not in members)
                _check(self._active(principal, manage=role == "manager"))
                pending[principal] = role
            elif action == "remove":
                members.pop(principal, None)
                pending.pop(principal, None)
                if not any(r == "manager" and self._active(p, manage=True)
                           for p, r in members.items()):
                    raise Conflict("Keep an active manager")
            else:
                raise ValueError("Unknown action")
        rev = group["revision"]
        group["revision"] += 1
        if not self.groups.replace_one({"_id": group["_id"], "revision": rev}, group, session=_session).matched_count:
            raise Conflict("Membership changed")

    def _resource(self, group, access, operation, args, session):
        if operation != "create":
            doc = self.records.find_one({"_id": args.get("id"), "group": group["_id"]}, session=session)
            _check(doc)
            return doc
        principal = collaboration_principal(access.identity)
        # Never register a personal tag in a workspace-wide vocabulary.
        tags = []
        for label in args.get("tags") or []:
            definition = organization.tag_definition(self.db, label)
            _check(definition and not definition.get("archived_at")
                   and (definition.get("status") or definition.get("state")) != "archived")
            tags.append(definition["slug"])
        token = getattr(access.identity, "token_id", None)
        return {
            "_id": uuid4().hex, "group": group["_id"], "version": 1,
            "visibility": args.get("visibility", "personal"), "creator": principal,
            "owner": memory_write_owner(access.identity) if token else principal,
            "archived": False,
            "scope": "project", "project": self.workspace, "tags": tags,
            **organization.canonical_fields(self.workspace, tags),
        }

    def _denial(self, group, access, op, doc, *, legacy=False):
        principal = collaboration_principal(access.identity)
        role = group["members"].get(principal)
        return protected_denial(access, op, doc, role, legacy=legacy)

    @_serialized
    def simulate(self, access, principal, operation, *, _session, **args):
        group = self._group(access, _session)
        self._manager(access, group)
        _check(operation in PROTECTED_SCOPES)
        if args.get("legacy_id"):
            _check(operation in {"read", "search", "export", "archive", "update", "delete"}
                   and self.legacy_store is not None and not args.get("id"))
            try:
                doc = self.legacy_store.get(args["legacy_id"], access=access, include_content=False)
            except NotFound as exc:
                raise AccessDenied("Protected resource unavailable") from exc
            _check(doc.get("workspace_slug") == self.workspace)
            doc = {**doc, "visibility": "shared", "archived": bool(doc.get("archived_at"))}
        elif operation != "create":
            doc = self._resource(group, access, operation, args, _session)
            _check(not self._denial(group, access, "read", doc))
        identity = self._active(principal)
        if not identity:
            return {"allowed": False, "rule": "identity", "suggestion": _HINTS["identity"],
                    "legacy_allowed": False, "change": "unchanged"}
        subject = MemoryAccessContext(identity)
        if operation == "create":
            doc = self._resource(group, subject, operation, args, _session)
            access.assert_filters(tags=doc["tags"], scope=doc["scope"])
        denial = self._denial(group, subject, operation, doc)
        old = self._denial(group, subject, operation, doc, legacy=True)
        return {"allowed": not denial, "rule": denial or "allowed",
                "suggestion": _HINTS.get(denial), "legacy_allowed": not old,
                "change": "unchanged" if bool(old) == bool(denial) else
                          ("denied" if denial else "newly_allowed")}

    @staticmethod
    def _view(doc):
        return {"id": doc["_id"], **{k: doc[k] for k in
                ("content", "version", "visibility", "archived", "tags", "workspace_slug")}}

    @_serialized
    def execute(self, access, operation, *, _session, **args):
        group = self._group(access, _session)
        _check(operation in PROTECTED_SCOPES)
        if operation == "search" and not args.get("id"):
            access.require("memory:read")
            principal = collaboration_principal(access.identity)
            _check(principal in group["members"])
            query = args.get("query", "").casefold()
            matches = []
            criteria = {"group": group["_id"], "archived": False,
                        "$or": [{"visibility": "shared"}, {"creator": principal}]}
            for row in self.records.find(criteria, session=_session).sort("_id", 1):
                if not self._denial(group, access, operation, row) and query in row["content"].casefold():
                    matches.append(self._view(row))
                    if len(matches) == 50:
                        break
            return matches
        doc = self._resource(group, access, operation, args, _session)
        _check(not self._denial(group, access, operation, doc))
        if operation in {"read", "search", "export"}:
            return self._view(doc)
        if operation in {"create", "update"} and not (args.get("content") or "").strip():
            raise ValueError("Content required")
        if operation == "create":
            doc["content"] = args["content"]
            self.records.insert_one(doc, session=_session)
            return self._view(doc)
        if args.get("version") != doc["version"]:
            raise Conflict("Refresh the record")
        match = {"_id": doc["_id"], "version": doc["version"]}
        if operation == "preview-share":
            secret = secrets.token_urlsafe()
            preview = {"hash": _digest(secret), "revision": group["revision"],
                       "expires": time.time() + 300}
            if not self.records.update_one(match, {"$set": {"preview": preview}}, session=_session).matched_count:
                raise Conflict("Refresh the record")
            return {"preview": secret, "workspace": self.workspace, "record": self._view(doc),
                    "audience": "Current and future workspace members within credential limits",
                    "members": len(group["members"])}
        if operation == "delete":
            if not self.records.delete_one(match, session=_session).deleted_count:
                raise Conflict("Refresh the record")
            return {"deleted": True}
        if operation == "share":
            match.update({"preview.hash": _digest(args.get("preview") or ""),
                          "preview.expires": {"$gt": time.time()},
                          "preview.revision": group["revision"]})
            changes = {"visibility": "shared"}
        elif operation == "archive":
            changes = {"archived": True}
        elif operation == "update":
            changes = {"content": args["content"]}
        else:
            raise ValueError("Unknown operation")
        result = self.records.update_one(match, {"$set": changes, "$inc": {"version": 1},
                                                 "$unset": {"preview": ""}}, session=_session)
        if not result.matched_count:
            raise Conflict("Refresh the record and preview")
        return {"id": doc["_id"], "version": doc["version"] + 1}
