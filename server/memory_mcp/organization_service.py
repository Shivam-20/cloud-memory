"""Shared organization management services for CLI and MCP clients.

The web API retains HTTP-specific request/response handling, while these
services provide the same validated, access-aware operations to local clients.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from . import organization
from .access import AccessDenied, MemoryAccessContext
from .store import MemoryStore, StoreError
from mcp.server.mcpserver.exceptions import ToolError


class OrganizationServiceError(ToolError):
    """A management request is invalid, unavailable, or not authorized."""


AuditCallback = Optional[Callable[..., None]]


class OrganizationService:
    def __init__(self, store: MemoryStore, identity: Any = None, audit: AuditCallback = None):
        self.store = store
        self.db = store._db
        self.identity = identity
        self.audit = audit

    @staticmethod
    def enabled() -> bool:
        return (os.environ.get("MEMORY_ORG_API", "") or "").strip().lower() in {"1", "true", "yes", "on"}

    def _ready(self) -> None:
        if not self.enabled():
            raise OrganizationServiceError("organization management is disabled (set MEMORY_ORG_API=1)")

    def _require(self, permission: str) -> None:
        if self.identity is not None and not self.identity.has_scope(permission):
            raise OrganizationServiceError(f"forbidden: missing {permission}")

    def _can_workspace(self, slug: str) -> bool:
        identity = self.identity
        return identity is None or getattr(identity, "kind", "") == "admin" or getattr(identity, "workspace_access", "all") == "all" or slug in (getattr(identity, "allowed_workspaces", None) or [])

    def _can_tags(self, slugs: List[str]) -> bool:
        if self.identity is None:
            return True
        allowed = MemoryAccessContext(self.identity).tag_allowlist()
        return not allowed or set(slugs).issubset(set(allowed))

    def _principal(self) -> str:
        identity = self.identity
        if identity is None:
            return "local:admin"
        kind = getattr(identity, "kind", "")
        name = str(getattr(identity, "name", "") or "")
        if kind == "token":
            return f"token:{getattr(identity, 'token_id', None) or name}"
        if kind == "oauth":
            return f"oauth:{name}"
        return f"user:{name or 'admin'}"

    def _audit(self, action: str, kind: str, resource_id: str, details: Optional[dict] = None) -> None:
        if self.audit:
            self.audit(action=action, resource_type=kind, resource_id=resource_id, details=details or {})

    def _workspace(self, value: str) -> tuple[str, dict]:
        slug = organization.resolve_workspace(self.db, value)
        record = self.db.workspaces.find_one({"slug": slug}) if slug else None
        if not record:
            raise OrganizationServiceError("workspace not found")
        if not self._can_workspace(slug):
            raise OrganizationServiceError("workspace is outside the caller's access")
        return slug, record

    def list_workspaces(self, include_archived: bool = False) -> List[dict]:
        self._ready()
        query = {} if include_archived else {"$or": [{"status": {"$nin": ["archived", "removing"]}}, {"status": {"$exists": False}}]}
        return [{k: v for k, v in row.items() if k != "_id"} for row in self.db.workspaces.find(query).sort("name", 1) if self._can_workspace(str(row.get("slug") or ""))]

    def create_workspace(self, slug: str, name: str, *, description: str = "", color: Optional[str] = None, icon: Optional[str] = None, pinned_tags: Optional[List[str]] = None, default_tags: Optional[List[str]] = None, default_scope: Optional[str] = None) -> dict:
        self._ready()
        self._require("workspace:manage")
        if self.identity is not None and getattr(self.identity, "kind", "") != "admin" and getattr(self.identity, "workspace_access", "all") != "all":
            raise OrganizationServiceError("only admins or unrestricted workspace managers may create workspaces")
        original = str(slug or "").strip()
        key = organization.normalize_slug(original)
        if original == "__unassigned__":
            raise OrganizationServiceError("__unassigned__ is reserved")
        if organization.workspace_definition(self.db, key) or self.db.workspaces.find_one({"aliases": key}):
            raise OrganizationServiceError("workspace slug conflicts with an existing workspace or alias")
        name = str(name or "").strip()
        description = str(description or "").strip()
        self._appearance(color, icon)
        if not name or len(name) > 120 or len(description) > 1000:
            raise OrganizationServiceError("name is required (max 120 chars); description max is 1000")
        from .schema import is_valid_scope
        if default_scope is not None and not is_valid_scope(default_scope):
            raise OrganizationServiceError("invalid default_scope")
        tags = organization.resolve_tag_slugs(self.db, default_tags)
        pins = organization.resolve_tag_slugs(self.db, pinned_tags)
        if not self._can_tags(tags + pins):
            raise OrganizationServiceError("workspace default/pinned tags are outside the caller's access")
        definitions = [self.db.tag_definitions.find_one({"slug": tag}) for tag in tags + pins]
        if any(not rec or (rec.get("status") or rec.get("state")) == "archived" or rec.get("archived_at") for rec in definitions):
            raise OrganizationServiceError("workspace tags must be active entries in the tag registry")
        now = datetime.now(timezone.utc)
        record = {"slug": key, "name": name, "description": description, "color": color, "icon": icon,
                  "pinned_tags": pins, "default_tags": tags, "default_scope": default_scope,
                  "status": "active", "created_at": now, "updated_at": now,
                  "created_by": self._principal(), "updated_by": self._principal()}
        self.db.workspaces.insert_one(record)
        record.pop("_id", None)
        self._audit("organization.workspace_create", "workspace", key)
        return record

    @staticmethod
    def _appearance(color: Optional[str], icon: Optional[str]) -> None:
        import re
        if color is not None and not re.fullmatch(r"(?:#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?|[a-z][a-z0-9-]{0,23})", color):
            raise OrganizationServiceError("color must be a named token or hex color")
        if icon is not None and not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", icon):
            raise OrganizationServiceError("icon must be a known identifier")

    def get_workspace(self, value: str) -> dict:
        self._ready()
        _slug, record = self._workspace(value)
        record.pop("_id", None)
        return record

    def update_workspace(self, value: str, updates: dict) -> dict:
        self._ready()
        self._require("workspace:manage")
        slug, _record = self._workspace(value)
        allowed_fields = {"name", "description", "color", "icon", "pinned_tags", "default_tags", "default_scope"}
        if set(updates) - allowed_fields:
            raise OrganizationServiceError("unsupported workspace fields")
        updates = {k: v for k, v in updates.items() if v is not None}
        self._appearance(updates.get("color"), updates.get("icon"))
        if "name" in updates:
            updates["name"] = str(updates["name"] or "").strip()
            if not updates["name"] or len(updates["name"]) > 120:
                raise OrganizationServiceError("name is required (max 120 chars)")
        if "description" in updates and len(str(updates["description"] or "")) > 1000:
            raise OrganizationServiceError("description max is 1000 characters")
        for field in ("default_tags", "pinned_tags"):
            if field in updates:
                values = organization.resolve_tag_slugs(self.db, updates[field])
                if not self._can_tags(values):
                    raise OrganizationServiceError(f"{field} are outside the caller's access")
                definitions = [self.db.tag_definitions.find_one({"slug": tag}) for tag in values]
                if any(not rec or (rec.get("status") or rec.get("state")) == "archived" or rec.get("archived_at") for rec in definitions):
                    raise OrganizationServiceError(f"{field} must reference active registered tags")
                updates[field] = values
        from .schema import is_valid_scope
        if updates.get("default_scope") is not None and not is_valid_scope(updates["default_scope"]):
            raise OrganizationServiceError("invalid default_scope")
        updates.update(updated_at=datetime.now(timezone.utc), updated_by=self._principal())
        self.db.workspaces.update_one({"slug": slug}, {"$set": updates})
        self._audit("organization.workspace_update", "workspace", slug, {"fields": sorted(updates)})
        result = self.db.workspaces.find_one({"slug": slug}) or {}
        result.pop("_id", None)
        return result

    def set_workspace_archived(self, value: str, archived: bool) -> dict:
        self._ready()
        self._require("workspace:manage")
        slug, record = self._workspace(value)
        if record.get("status") == "removing":
            raise OrganizationServiceError("workspace removal is in progress")
        now = datetime.now(timezone.utc)
        fields = {"status": "archived" if archived else "active", "archived_at": now if archived else None,
                  "updated_at": now, "updated_by": self._principal()}
        self.db.workspaces.update_one({"slug": slug}, {"$set": fields})
        self._audit(f"organization.workspace_{'archive' if archived else 'unarchive'}", "workspace", slug)
        result = self.db.workspaces.find_one({"slug": slug}) or {}
        result.pop("_id", None)
        return result

    def list_tags(self) -> List[dict]:
        self._ready()
        allowed = MemoryAccessContext(self.identity).tag_allowlist() if self.identity is not None else []
        query = {"status": {"$ne": "archived"}}
        rows = list(self.db.tag_definitions.find(query).sort("label", 1))
        return [{k: v for k, v in row.items() if k != "_id"} for row in rows if not allowed or row.get("slug") in allowed]

    def create_tag(self, label: str, *, slug: Optional[str] = None, description: str = "", color: Optional[str] = None) -> dict:
        self._ready()
        self._require("tag:manage")
        label = str(label or "").strip()
        key = organization.normalize_slug(slug or label)
        if not label or len(label) > 120 or len(description or "") > 1000:
            raise OrganizationServiceError("label is required (max 120 chars); description max is 1000")
        self._appearance(color, None)
        if self.db.tag_definitions.find_one({"$or": [{"slug": key}, {"aliases": key}]}):
            raise OrganizationServiceError("tag slug conflicts with an existing tag or alias")
        now = datetime.now(timezone.utc)
        record = {"slug": key, "label": label, "description": str(description or "").strip(), "color": color,
                  "aliases": [], "status": "active", "created_at": now, "updated_at": now,
                  "created_by": self._principal(), "updated_by": self._principal()}
        self.db.tag_definitions.insert_one(record)
        record.pop("_id", None)
        self._audit("organization.tag_create", "tag", key)
        return record

    def update_tag(self, value: str, updates: dict) -> dict:
        self._ready()
        self._require("tag:manage")
        definition = organization.tag_definition(self.db, value)
        key = str(definition.get("slug")) if definition else organization.normalize_slug(value)
        record = definition
        if not record:
            raise OrganizationServiceError("tag not found")
        if not self._can_tags([key]):
            raise OrganizationServiceError("tag is outside the caller's access")
        if set(updates) - {"label", "description", "color"}:
            raise OrganizationServiceError("unsupported tag fields")
        updates = {k: v for k, v in updates.items() if v is not None}
        if "label" in updates:
            updates["label"] = str(updates["label"] or "").strip()
            if not updates["label"] or len(updates["label"]) > 120:
                raise OrganizationServiceError("label is required (max 120 chars)")
        if "description" in updates and len(str(updates["description"] or "")) > 1000:
            raise OrganizationServiceError("description max is 1000 characters")
        self._appearance(updates.get("color"), None)
        updates.update(updated_at=datetime.now(timezone.utc), updated_by=self._principal())
        self.db.tag_definitions.update_one({"slug": key}, {"$set": updates})
        self._audit("organization.tag_update", "tag", key, {"fields": sorted(updates)})
        result = self.db.tag_definitions.find_one({"slug": key}) or {}
        result.pop("_id", None)
        return result

    def list_views(self) -> List[dict]:
        self._ready()
        principal = self._principal()
        rows = list(self.db.saved_views.find({"archived_at": None}).sort("updated_at", -1))
        rows += list(self.db.saved_views.find({"archived_at": {"$exists": False}}).sort("updated_at", -1))
        result, seen = [], set()
        for row in rows:
            if row.get("_id") in seen:
                continue
            if row.get("visibility") == "private" and row.get("owner_principal") != principal:
                continue
            if row.get("visibility") == "workspace":
                if not self._can_workspace(str(row.get("workspace_slug") or "")):
                    continue
                workspace = self.db.workspaces.find_one({"slug": row.get("workspace_slug")})
                if workspace and (workspace.get("status") or workspace.get("state")) in {"archived", "removing"}:
                    continue
            seen.add(row.get("_id"))
            row.pop("_id", None)
            result.append(row)
        return result

    def create_view(self, name: str, *, visibility: str = "private", workspace: Optional[str] = None, filters: Optional[dict] = None) -> dict:
        self._ready()
        name = str(name or "").strip()
        visibility = str(visibility or "private").strip().lower()
        if not name or len(name) > 120 or visibility not in {"private", "workspace"}:
            raise OrganizationServiceError("name is required (max 120 chars); visibility must be private or workspace")
        workspace_slug = None
        if visibility == "workspace":
            self._require("workspace:manage")
            if not workspace:
                raise OrganizationServiceError("workspace is required for shared views")
            workspace_slug, rec = self._workspace(workspace)
            if (rec.get("status") or "active") != "active":
                raise OrganizationServiceError("shared views require an active workspace")
        clean_filters = self._view_filters(filters or {})
        if visibility == "workspace" and clean_filters.get("workspace") not in (None, workspace_slug):
            raise OrganizationServiceError("shared view filters must stay within the view's workspace")
        now = datetime.now(timezone.utc)
        record = {"id": uuid.uuid4().hex, "name": name, "owner_principal": self._principal(),
                  "visibility": visibility, "workspace_slug": workspace_slug, "filters": clean_filters,
                  "created_at": now, "updated_at": now, "archived_at": None}
        if self.db.saved_views.find_one({"name": name, "owner_principal": record["owner_principal"], "visibility": visibility, "workspace_slug": workspace_slug, "archived_at": None}):
            raise OrganizationServiceError("view name already exists in this context")
        self.db.saved_views.insert_one(record)
        record.pop("_id", None)
        self._audit("organization.view_create", "saved_view", record["id"], {"visibility": visibility, "workspace": workspace_slug})
        return record

    def update_view(self, view_id: str, *, name: Optional[str] = None, filters: Optional[dict] = None) -> dict:
        self._ready()
        record = self.db.saved_views.find_one({"id": view_id})
        if not record:
            raise OrganizationServiceError("view not found")
        if record.get("visibility") == "private":
            if record.get("owner_principal") != self._principal():
                raise OrganizationServiceError("view not found")
        else:
            self._require("workspace:manage")
            if not self._can_workspace(str(record.get("workspace_slug") or "")):
                raise OrganizationServiceError("view not found")
        updates = {"updated_at": datetime.now(timezone.utc)}
        if name is not None:
            clean_name = str(name).strip()
            if not clean_name or len(clean_name) > 120:
                raise OrganizationServiceError("name is required (max 120 chars)")
            duplicate = self.db.saved_views.find_one({"id": {"$ne": view_id}, "name": clean_name,
                "owner_principal": record.get("owner_principal"), "visibility": record.get("visibility"),
                "workspace_slug": record.get("workspace_slug"), "archived_at": None})
            if duplicate:
                raise OrganizationServiceError("view name already exists in this context")
            updates["name"] = clean_name
        if filters is not None:
            normalized = self._view_filters(filters)
            if record.get("visibility") == "workspace" and normalized.get("workspace") not in (None, record.get("workspace_slug")):
                raise OrganizationServiceError("shared view filters must stay within the view's workspace")
            updates["filters"] = normalized
        self.db.saved_views.update_one({"id": view_id}, {"$set": updates})
        self._audit("organization.view_update", "saved_view", view_id)
        return {k: v for k, v in {**record, **updates}.items() if k != "_id"}

    def _view_filters(self, filters: dict) -> dict:
        allowed = {"query", "workspace", "tags", "tag_match", "type", "scope", "agent", "since", "status", "mode", "sort", "view_mode"}
        if set(filters) - allowed:
            raise OrganizationServiceError("unsupported saved-view filter")
        if filters.get("tag_match", "any") not in {"any", "all"}:
            raise OrganizationServiceError("tag_match must be any or all")
        from .schema import is_valid_scope, is_valid_type
        if filters.get("type") and not is_valid_type(filters["type"]):
            raise OrganizationServiceError("invalid memory type")
        if filters.get("scope") and not is_valid_scope(filters["scope"]):
            raise OrganizationServiceError("invalid memory scope")
        if filters.get("status", "active") not in {"active", "archived", "all"}:
            raise OrganizationServiceError("status must be active, archived, or all")
        if filters.get("mode", "hybrid") not in {"hybrid", "semantic", "keyword"}:
            raise OrganizationServiceError("invalid search mode")
        if filters.get("sort", "updated") not in {"updated", "created", "relevance", "title"}:
            raise OrganizationServiceError("invalid sort mode")
        if len(str(filters.get("query") or "")) > 500:
            raise OrganizationServiceError("query is too long")
        raw_tags = filters.get("tags", [])
        if not isinstance(raw_tags, list) or len(raw_tags) > 50 or any(not isinstance(tag, str) or len(tag) > 120 for tag in raw_tags):
            raise OrganizationServiceError("tags must be a list of at most 50 strings (max 120 chars each)")
        normalized = dict(filters)
        if normalized.get("workspace"):
            workspace = organization.resolve_workspace(self.db, str(normalized["workspace"]), allow_unassigned=True)
            if workspace != "__unassigned__" and not self.db.workspaces.find_one({"slug": workspace}):
                raise OrganizationServiceError("saved-view filters must reference a registered workspace")
            if workspace != "__unassigned__" and not self._can_workspace(str(workspace)):
                raise OrganizationServiceError("saved-view workspace is outside the caller's access")
            if workspace == "__unassigned__" and self.identity is not None and getattr(self.identity, "workspace_access", "all") == "selected" and workspace not in (getattr(self.identity, "allowed_workspaces", None) or []):
                raise OrganizationServiceError("saved-view workspace is outside the caller's access")
            normalized["workspace"] = workspace
        tags = organization.resolve_tag_slugs(self.db, normalized.get("tags") or [])
        if any(not self.db.tag_definitions.find_one({"slug": tag}) for tag in tags):
            raise OrganizationServiceError("saved-view filters must reference registered tags")
        if tags and not self._can_tags(tags):
            raise OrganizationServiceError("saved-view tags are outside the caller's access")
        if tags:
            normalized["tags"] = tags
        return normalized

    def delete_view(self, view_id: str) -> dict:
        self._ready()
        rec = self.db.saved_views.find_one({"id": view_id})
        if not rec:
            raise OrganizationServiceError("view not found")
        if rec.get("visibility") == "private":
            if rec.get("owner_principal") != self._principal():
                raise OrganizationServiceError("view not found")
        else:
            self._require("workspace:manage")
            if not self._can_workspace(str(rec.get("workspace_slug") or "")):
                raise OrganizationServiceError("view not found")
        self.db.saved_views.delete_one({"id": view_id})
        self._audit("organization.view_delete", "saved_view", view_id)
        return {"deleted": True, "id": view_id}

    def _audit_operation(self, kind: str, source: str, action: str, target: Optional[str], operation: dict) -> None:
        self._audit(f"organization.{kind}_{action}", kind, source, {"target": target, "operation_id": operation.get("id"), "processed": operation.get("processed", 0), "errors": len(operation.get("errors") or [])})

    def remove_workspace(self, value: str, *, action: str, target: Optional[str] = None, dry_run: bool = False, idempotency_key: str, batch_size: int = 100) -> dict:
        self._ready()
        self._require("workspace:manage")
        source, source_rec = self._workspace(value)
        action = str(action or "").strip().lower()
        if action not in {"archive", "reassign", "unassign"}:
            raise OrganizationServiceError("action must be archive, reassign, or unassign")
        key = str(idempotency_key or "").strip()
        if not key or len(key) > 128:
            raise OrganizationServiceError("idempotency_key is required (max 128 characters)")
        batch_size = max(1, min(int(batch_size), 250))
        if action in {"reassign", "unassign"} and not organization.dual_write_enabled():
            raise OrganizationServiceError("organization dual-write must be enabled before workspace reassignment")
        target_slug = None
        if action == "reassign":
            if not target:
                raise OrganizationServiceError("target workspace is required for reassign")
            target_slug, target_rec = self._workspace(target)
            if target_slug == source or (target_rec.get("status") or "active") != "active":
                raise OrganizationServiceError("target workspace must be a different active workspace")
        filter_, _, _ = self.store._workspace_filter(source, None, include_archived_workspaces=True)
        total = self.db[self.store._cfg.memory_collection].count_documents(filter_)
        aliases = list(source_rec.get("aliases") or [])
        grant_counts = {}
        for collection in ("users", "api_tokens", "oauth_codes", "oauth_tokens"):
            try:
                grant_counts[collection] = self.db[collection].count_documents({"$or": [{"allowed_workspaces": {"$in": [source, *aliases]}}, {"allowed_projects": {"$in": [source, *aliases]}}]})
            except Exception:
                grant_counts[collection] = 0
        views = list(self.db.saved_views.find({"visibility": "workspace", "workspace_slug": source}, {"id": 1, "name": 1}))
        conflicts = []
        if action == "reassign":
            for view in views:
                if self.db.saved_views.find_one({"visibility": "workspace", "workspace_slug": target_slug, "name": view.get("name"), "archived_at": None}):
                    conflicts.append({"id": view.get("id"), "name": view.get("name")})
        summary = {"source": source, "action": action, "target": target_slug, "memories": total,
                   "shared_views": len(views), "view_conflicts": conflicts,
                   "workspace_defaults": {field: list(source_rec.get(field) or []) for field in ("default_tags", "pinned_tags")} |
                                         {"default_scope": source_rec.get("default_scope"), "default_view_id": source_rec.get("default_view_id")},
                   "grants_to_remove": grant_counts}
        if dry_run:
            return {"dry_run": True, "summary": summary}
        if conflicts:
            raise OrganizationServiceError("target workspace has conflicting shared-view names")
        self._require_operation_index()
        op = self.db.organization_operations.find_one({"idempotency_key": key})
        now = datetime.now(timezone.utc)
        if not op and (source_rec.get("status") or "active") in {"archived", "removing"}:
            raise OrganizationServiceError("workspace is archived or another removal is active")
        if op and (op.get("kind") != "workspace_remove" or any((op.get(k) != val) for k, val in (("source", source), ("action", action), ("target", target_slug)))):
            raise OrganizationServiceError("idempotency key was already used for a different operation")
        if op and op.get("state") == "complete":
            return self._public_operation(op)
        if not op:
            high = next(iter(self.db[self.store._cfg.memory_collection].find(filter_, {"_id": 1}).sort("_id", -1).limit(1)), None)
            op = {"id": uuid.uuid4().hex, "idempotency_key": key, "kind": "workspace_remove", "source": source,
                  "aliases": aliases, "action": action, "target": target_slug, "state": "running", "cursor": "",
                  "high_water": str(high["_id"]) if high else "", "processed": 0, "version": 1, "errors": [],
                  "created_at": now, "updated_at": now, "lease_until": now, "lease_token": None}
            self.db.organization_operations.insert_one(op)
        self.db.workspaces.update_one({"slug": source, "status": {"$nin": ["archived", "removing"]}}, {"$set": {"status": "removing", "updated_at": now}})
        return self._workspace_batch(op, source, aliases, action, target_slug, filter_, views, batch_size)

    def _workspace_batch(self, op: dict, source: str, aliases: list, action: str, target: Optional[str], filter_: dict, views: list, batch_size: int) -> dict:
        now = datetime.now(timezone.utc)
        token = uuid.uuid4().hex
        acquired = self.db.organization_operations.find_one_and_update({"_id": op["_id"], "state": "running", "$or": [{"lease_until": {"$lte": now}}, {"lease_until": None}]}, {"$set": {"lease_token": token, "lease_until": now + timedelta(seconds=60), "updated_at": now}, "$inc": {"version": 1}}, return_document=True)
        if not acquired:
            raise OrganizationServiceError("operation is already being processed")
        high = str(acquired.get("high_water") or "")
        query = {"$and": [filter_, {"_id": {"$gt": str(acquired.get('cursor') or ''), "$lte": high}}]} if high else {"_id": {"$in": []}}
        rows = list(self.db[self.store._cfg.memory_collection].find(query, {"_id": 1}).sort("_id", 1).limit(batch_size))
        context = MemoryAccessContext(self.identity, scope_alternatives={"memory:write": ("memory:write", "workspace:manage"), "memory:delete": ("memory:delete", "workspace:manage")}) if self.identity is not None else None
        for item in rows:
            mid = str(item["_id"])
            try:
                if action == "archive":
                    self.store.archive(mid, access=context)
                elif action == "reassign":
                    self.store.update(mid, workspace=target, access=context)
                else:
                    self.store.update(mid, unassign_workspace=True, access=context)
            except Exception as exc:
                filt = {"_id": acquired["_id"], "lease_token": token}
                self.db.organization_operations.update_one(filt, {"$pull": {"errors": {"id": mid}}})
                self.db.organization_operations.update_one(filt, {"$push": {"errors": {"$each": [{"id": mid, "error": str(exc)[:240]}], "$slice": -100}}, "$set": {"updated_at": datetime.now(timezone.utc)}, "$inc": {"version": 1}})
                break
            filt = {"_id": acquired["_id"], "lease_token": token}
            self.db.organization_operations.update_one(filt, {"$pull": {"errors": {"id": mid}}})
            self.db.organization_operations.update_one(filt, {"$set": {"cursor": mid, "updated_at": datetime.now(timezone.utc)}, "$inc": {"processed": 1, "version": 1}})
        latest = self.db.organization_operations.find_one({"_id": acquired["_id"], "lease_token": token}) or {}
        cursor = str(latest.get("cursor") or "")
        more_q = {"$and": [filter_, {"_id": {"$gt": cursor, "$lte": high}}]} if high else {"_id": {"$in": []}}
        more = self.db[self.store._cfg.memory_collection].find_one(more_q, {"_id": 1}) is not None
        now = datetime.now(timezone.utc)
        if not more:
            self.db.workspaces.update_one({"slug": source}, {"$set": {"status": "archived", "archived_at": now, "updated_at": now}})
            if action in {"reassign", "unassign"}:
                for coll in ("users", "api_tokens", "oauth_codes", "oauth_tokens"):
                    self.db[coll].update_many({"$or": [{"allowed_workspaces": {"$in": [source, *aliases]}}, {"allowed_projects": {"$in": [source, *aliases]}}]}, {"$pull": {"allowed_workspaces": {"$in": [source, *aliases]}, "allowed_projects": {"$in": [source, *aliases]}}, "$set": {"updated_at": now}})
                if action == "unassign":
                    self.db.saved_views.update_many({"visibility": "workspace", "workspace_slug": source}, {"$set": {"archived_at": now, "updated_at": now}})
                elif target:
                    for view in views:
                        current = self.db.saved_views.find_one({"id": view.get("id")}) or {}
                        filters = dict(current.get("filters") or {})
                        if filters.get("workspace") == source:
                            filters["workspace"] = target
                        self.db.saved_views.update_one({"id": view.get("id")}, {"$set": {"workspace_slug": target, "filters": filters, "updated_at": now}})
                self.db.workspaces.update_one({"slug": source}, {"$unset": {"default_view_id": ""}})
                self.db.saved_views.update_many({"visibility": "private", "filters.workspace": source}, {"$set": {"stale": True, "updated_at": now}})
            self.db.organization_operations.update_one({"_id": acquired["_id"], "lease_token": token}, {"$set": {"state": "complete", "completed_at": now, "lease_token": None, "lease_until": now, "updated_at": now}, "$inc": {"version": 1}})
            self._audit_operation("workspace", source, "remove", target, latest)
        else:
            self.db.organization_operations.update_one({"_id": acquired["_id"], "lease_token": token}, {"$set": {"lease_token": None, "lease_until": now, "updated_at": now}, "$inc": {"version": 1}})
        result = self.db.organization_operations.find_one({"_id": acquired["_id"]}) or {}
        result["has_more"] = more
        return self._public_operation(result)

    def _require_operation_index(self) -> None:
        info = self.db.organization_operations.index_information()
        if not any(i.get("unique") and i.get("key") == [("idempotency_key", 1)] for i in info.values()):
            raise OrganizationServiceError("organization operation indexes are not installed")

    @staticmethod
    def _public_operation(op: dict) -> dict:
        op.pop("_id", None)
        op.pop("lease_token", None)
        op.pop("lease_until", None)
        return op

    def remove_tag(self, source_value: str, *, action: str, target_value: Optional[str] = None, dry_run: bool = False, idempotency_key: Optional[str] = None, batch_size: int = 100) -> dict:
        self._ready()
        self._require("tag:manage")
        action = str(action or "").strip().lower()
        if action not in {"archive", "merge", "detach"}:
            raise OrganizationServiceError("action must be archive, merge, or detach")
        source_definition = organization.tag_definition(self.db, source_value)
        source = str(source_definition.get("slug")) if source_definition else organization.normalize_slug(source_value)
        definition = source_definition
        if not definition:
            raise OrganizationServiceError("tag not found")
        if not self._can_tags([source]):
            raise OrganizationServiceError("tag is outside the caller's access")
        target_rec = organization.tag_definition(self.db, target_value) if target_value else None
        target = str(target_rec.get("slug")) if target_rec else (organization.normalize_slug(target_value) if target_value else None)
        if action == "merge" and (not target or target == source):
            raise OrganizationServiceError("merge requires a different target tag")
        if action != "merge" and target_value:
            raise OrganizationServiceError("target is only valid for merge")
        if action in {"merge", "detach"} and not organization.dual_write_enabled():
            raise OrganizationServiceError("organization dual-write must be enabled before tag merge or detach")
        if action == "merge":
            if not self._can_tags([target]):
                raise OrganizationServiceError("target tag is outside the caller's access")
            organization.validate_tag_registry(self.db, [target], MemoryAccessContext(self.identity) if self.identity is not None else None)
        names = list(dict.fromkeys(v for v in [source, definition.get("label"), definition.get("name"), *(definition.get("aliases") or [])] if isinstance(v, str) and v))
        filt = {"$or": [{"tag_slugs": source}, {"tags": {"$in": names}}]}
        count = self.db[self.store._cfg.memory_collection].count_documents(filt)
        context = MemoryAccessContext(self.identity, scope_alternatives={"memory:write": ("memory:write", "tag:manage")}) if self.identity is not None else None
        for doc in self.db[self.store._cfg.memory_collection].find(filt):
            if context:
                try:
                    context.assert_access(doc, scope="memory:write")
                except AccessDenied as exc:
                    raise OrganizationServiceError("all affected memories must be accessible for tag removal") from exc
        if dry_run:
            return {"dry_run": True, "summary": {"source": source, "target": target, "action": action, "memories": count}}
        if action == "archive":
            now = datetime.now(timezone.utc)
            self.db.tag_definitions.update_one({"slug": source}, {"$set": {"status": "archived", "archived_at": now, "updated_at": now}})
            self._audit("organization.tag_archive", "tag", source, {"count": count})
            return {"action": action, "source": source, "target": None, "count": count, "state": "complete", "has_more": False}
        self._require_operation_index()
        key = str(idempotency_key or f"tag:{action}:{source}:{target or ''}").strip()
        if not key or len(key) > 128:
            raise OrganizationServiceError("idempotency_key must be 1-128 characters")
        now = datetime.now(timezone.utc)
        op = self.db.organization_operations.find_one({"idempotency_key": key})
        if op and any(op.get(k) != v for k, v in (("kind", "tag_remove"), ("source", source), ("action", action), ("target", target))):
            raise OrganizationServiceError("idempotency key was already used for a different operation")
        if op and op.get("state") == "complete":
            return self._public_operation(op)
        if not op:
            high = next(iter(self.db[self.store._cfg.memory_collection].find(filt, {"_id": 1}).sort("_id", -1).limit(1)), None)
            op = {"id": uuid.uuid4().hex, "idempotency_key": key, "kind": "tag_remove", "source": source, "action": action,
                  "target": target, "source_names": names, "state": "running", "cursor": "", "high_water": str(high["_id"]) if high else "",
                  "processed": 0, "version": 1, "errors": [], "lease_token": None, "lease_until": now, "created_at": now, "updated_at": now}
            self.db.organization_operations.insert_one(op)
        token = uuid.uuid4().hex
        acquired = self.db.organization_operations.find_one_and_update({"_id": op["_id"], "state": "running", "$or": [{"lease_until": {"$lte": now}}, {"lease_until": None}]}, {"$set": {"lease_token": token, "lease_until": now + timedelta(seconds=60), "updated_at": now}, "$inc": {"version": 1}}, return_document=True)
        if not acquired:
            raise OrganizationServiceError("tag operation is already being processed")
        high, cursor = str(acquired.get("high_water") or ""), str(acquired.get("cursor") or "")
        q = {"$and": [filt, {"_id": {"$gt": cursor, "$lte": high}}]} if high else {"_id": {"$in": []}}
        rows = list(self.db[self.store._cfg.memory_collection].find(q, {"_id": 1, "tags": 1}).sort("_id", 1).limit(max(1, min(int(batch_size), 250))))
        for row in rows:
            mid = str(row["_id"])
            values = list(row.get("tags") or [])
            values = [target if action == "merge" and value in names else value for value in values]
            if action == "detach":
                values = [value for value in values if value not in names]
            try:
                self.store.update(mid, tags=list(dict.fromkeys(values)), access=context)
            except Exception as exc:
                op_filter = {"_id": acquired["_id"], "lease_token": token}
                self.db.organization_operations.update_one(op_filter, {"$pull": {"errors": {"id": mid}}})
                self.db.organization_operations.update_one(op_filter, {"$push": {"errors": {"$each": [{"id": mid, "error": str(exc)[:240]}], "$slice": -100}}, "$inc": {"version": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}})
                break
            op_filter = {"_id": acquired["_id"], "lease_token": token}
            self.db.organization_operations.update_one(op_filter, {"$pull": {"errors": {"id": mid}}})
            self.db.organization_operations.update_one(op_filter, {"$set": {"cursor": mid, "updated_at": datetime.now(timezone.utc)}, "$inc": {"processed": 1, "version": 1}})
        latest = self.db.organization_operations.find_one({"_id": acquired["_id"], "lease_token": token}) or {}
        cursor = str(latest.get("cursor") or "")
        next_q = {"$and": [filt, {"_id": {"$gt": cursor, "$lte": high}}]} if high else {"_id": {"$in": []}}
        more = self.db[self.store._cfg.memory_collection].find_one(next_q, {"_id": 1}) is not None
        now = datetime.now(timezone.utc)
        if not more:
            self._reconcile_tag_references(source, names, target if action == "merge" else None, now)
            self.db.organization_operations.update_one({"_id": acquired["_id"], "lease_token": token}, {"$set": {"state": "complete", "completed_at": now, "lease_token": None, "lease_until": now, "updated_at": now}, "$inc": {"version": 1}})
            self._audit("organization.tag_" + action, "tag", source, {"target": target, "operation_id": op.get("id"), "processed": latest.get("processed", 0)})
        else:
            self.db.organization_operations.update_one({"_id": acquired["_id"], "lease_token": token}, {"$set": {"lease_token": None, "lease_until": now, "updated_at": now}, "$inc": {"version": 1}})
        result = self.db.organization_operations.find_one({"_id": acquired["_id"]}) or {}
        result["has_more"] = more
        return self._public_operation(result)

    def _reconcile_tag_references(self, source: str, names: list, target: Optional[str], now: datetime) -> None:
        for collection, fields in (("workspaces", ("default_tags", "pinned_tags")), ("saved_views", ("filters.tags",)), ("api_tokens", ("allowed_tag_slugs", "allowed_tags")), ("oauth_codes", ("allowed_tag_slugs", "allowed_tags")), ("oauth_tokens", ("allowed_tag_slugs", "allowed_tags"))):
            for record in self.db[collection].find({"$or": [{field: {"$in": names}} for field in fields]}):
                changes = {}
                for field in fields:
                    values = list((record.get("filters") or {}).get("tags") or []) if field == "filters.tags" else list(record.get(field) or [])
                    if any(v in names for v in values):
                        values = [target if target and v in names else v for v in values]
                        if target is None:
                            values = [v for v in values if v not in names]
                        if field == "filters.tags":
                            filters = dict(record.get("filters") or {})
                            filters["tags"] = list(dict.fromkeys(values))
                            changes["filters"] = filters
                        else:
                            changes[field] = list(dict.fromkeys(values))
                if changes:
                    self.db[collection].update_one({"_id": record["_id"]}, {"$set": changes})
        definition_update = {"status": "archived", "archived_at": now, "updated_at": now}
        if target:
            definition_update["aliases"] = list(dict.fromkeys([*names, target]))
        self.db.tag_definitions.update_one({"slug": source}, {"$set": definition_update})
