"""Shared memory authorization policy for REST and remote MCP callers.

The policy is store-agnostic: callers pass a resolved identity object (or
``None`` for the unrestricted local operator). Legacy project/tag ACLs remain
active until ``MEMORY_ORG_AUTH`` enables the canonical workspace/tag policy.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import organization


class AccessDenied(PermissionError):
    """The caller cannot access or write the requested memory scope."""


def _is_unrestricted(identity: Any) -> bool:
    return identity is None or getattr(identity, "kind", None) == "admin"


def memory_owner(identity: Any) -> Optional[str]:
    """Owner filter for memory queries, or ``None`` when the caller sees all."""
    if identity is None:
        return None
    resolver = getattr(identity, "memory_owner", None)
    if callable(resolver):
        return resolver()
    if getattr(identity, "kind", None) == "admin":
        return None
    owner_key = getattr(identity, "owner_key", None)
    if owner_key is not None:
        return owner_key
    if getattr(identity, "memory_access", "own") == "own":
        return getattr(identity, "token_id", None)
    return None


def memory_write_owner(identity: Any) -> Optional[str]:
    """Stable provenance owner to stamp on creates, independent of read access."""
    if identity is None or getattr(identity, "kind", None) == "admin":
        return None
    kind = getattr(identity, "kind", None)
    token_id = getattr(identity, "token_id", None)
    if kind in {"token", "oauth"} and token_id:
        return token_id
    owner_key = getattr(identity, "owner_key", None)
    if owner_key is not None:
        return owner_key
    if kind == "user":
        return getattr(identity, "name", None)
    if getattr(identity, "memory_access", "own") == "own":
        return memory_owner(identity)
    return None


def allowlists(identity: Any) -> Tuple[List[str], List[str], List[str]]:
    """Legacy project, tag, and memory-scope allowlists."""
    if _is_unrestricted(identity) or getattr(identity, "kind", None) == "user":
        return [], [], []
    return (
        list(getattr(identity, "allowed_projects", None) or []),
        list(getattr(identity, "allowed_tags", None) or []),
        list(getattr(identity, "allowed_memory_scopes", None) or []),
    )


def scope_acl_active(identity: Any) -> bool:
    """True when the caller opted into treating ``scope`` as an access boundary."""
    if _is_unrestricted(identity):
        return False
    return bool(getattr(identity, "scope_acl", 0))


def _scope_acl_owner(identity: Any) -> Optional[str]:
    owner = getattr(identity, "owner_key", None)
    return owner if owner is not None else getattr(identity, "token_id", None)


def _legacy_scope_acl_branches(identity: Any) -> List[Dict[str, Any]]:
    projects = list(getattr(identity, "allowed_projects", None) or [])
    name = getattr(identity, "name", None)
    owner = _scope_acl_owner(identity)
    return [
        {"scope": "global"},
        {"scope": "project", "project": {"$in": projects}},
        {"scope": "agent", "agent": {"$in": [name] if name else []}},
        {"scope": "user", "owner": owner},
    ]


def scope_acl_branches(identity: Any) -> Optional[List[Dict[str, Any]]]:
    """Mongo ``$or`` branches implementing the caller's optional scope ACL."""
    if not scope_acl_active(identity):
        return None
    if not organization.auth_enabled():
        return _legacy_scope_acl_branches(identity)

    name = getattr(identity, "name", None)
    owner = _scope_acl_owner(identity)
    workspace_mode = getattr(identity, "workspace_access", "all")
    workspaces = list(getattr(identity, "allowed_workspaces", None) or [])
    project_branch: Dict[str, Any] = {"scope": "project"}
    if workspace_mode == "selected":
        selected = [slug for slug in workspaces if slug != "__unassigned__"]
        project_branch["workspace_slug"] = {"$in": selected}
    return [
        {"scope": "global"},
        project_branch,
        {"scope": "agent", "agent": {"$in": [name] if name else []}},
        {"scope": "user", "owner": owner if owner is not None else {"$in": []}},
    ]


def _and(parts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return {"$and": parts}


def _legacy_memory_constraint(identity: Any) -> Optional[Dict[str, Any]]:
    projects, tags, scopes = allowlists(identity)
    parts: Dict[str, Any] = {}
    if projects:
        parts["project"] = {"$in": projects}
    if tags:
        parts["tags"] = {"$in": tags}
    if scopes:
        parts["scope"] = {"$in": scopes}
    branches = scope_acl_branches(identity)
    if branches:
        parts["$or"] = branches
    return parts or None


def _canonical_tag_allowlist(identity: Any) -> List[str]:
    slugs = list(getattr(identity, "allowed_tag_slugs", None) or [])
    if slugs:
        return slugs
    tags = list(getattr(identity, "allowed_tags", None) or [])
    if not tags:
        return []
    try:
        return organization.tag_slugs(tags)
    except organization.OrganizationValidationError:
        # An invalid legacy ACL must not become an unrestricted ACL.
        return ["\x00invalid-tag-acl"]


def _canonical_workspace_clause(identity: Any) -> Dict[str, Any] | None:
    mode = getattr(identity, "workspace_access", "all")
    if mode == "all":
        return None
    if mode != "selected":
        return {"_id": {"$in": []}}
    workspaces = list(getattr(identity, "allowed_workspaces", None) or [])
    assigned = [slug for slug in workspaces if slug != "__unassigned__"]
    ready = {"organization_schema_version": {"$gte": organization.ORGANIZATION_SCHEMA_VERSION}}
    branches: List[Dict[str, Any]] = []
    if assigned:
        branches.append({**ready, "workspace_slug": {"$in": assigned}})
    if "__unassigned__" in workspaces:
        branches.append({
            **ready,
            "workspace_slug": {"$in": [None], "$exists": True},
        })
    if not branches:
        return {"_id": {"$in": []}}
    return branches[0] if len(branches) == 1 else {"$or": branches}


def memory_constraint(identity: Any) -> Optional[Dict[str, Any]]:
    """Build one Mongo match for ownership and every active memory ACL."""
    if not organization.auth_enabled():
        return _legacy_memory_constraint(identity)
    if _is_unrestricted(identity):
        return None

    parts: List[Dict[str, Any]] = []
    # Invalid modes and own principals with no resolvable owner fail closed.
    memory_access = getattr(identity, "memory_access", "own")
    if memory_access not in {"own", "all"}:
        parts.append({"_id": {"$in": []}})
    elif memory_access == "own":
        owner = memory_owner(identity)
        if owner is None:
            parts.append({"_id": {"$in": []}})
        else:
            parts.append({"owner": owner})

    workspace_clause = _canonical_workspace_clause(identity)
    if workspace_clause:
        parts.append(workspace_clause)

    tags = _canonical_tag_allowlist(identity)
    if tags:
        parts.append({
            "tag_slugs": {"$in": tags},
            "organization_schema_version": {"$gte": organization.ORGANIZATION_SCHEMA_VERSION},
        })

    scopes = list(getattr(identity, "allowed_memory_scopes", None) or [])
    if scopes:
        parts.append({"scope": {"$in": scopes}})
    branches = scope_acl_branches(identity)
    if branches:
        parts.append({"$or": branches})
    return _and(parts)


def _scope_acl_allows(identity: Any, doc: Dict[str, Any]) -> bool:
    """Python mirror of :func:`scope_acl_branches` for point reads."""
    scope = (doc.get("scope") or "global").strip().lower()
    if scope == "global":
        return True
    if scope == "project":
        if organization.auth_enabled():
            if getattr(identity, "workspace_access", "all") == "all":
                return True
            workspace = doc.get("workspace_slug")
            return workspace in (getattr(identity, "allowed_workspaces", None) or []) and workspace != "__unassigned__"
        projects = list(getattr(identity, "allowed_projects", None) or [])
        return (doc.get("project") or None) in projects
    if scope == "agent":
        name = getattr(identity, "name", None)
        return name is not None and (doc.get("agent") or None) == name
    if scope == "user":
        owner = _scope_acl_owner(identity)
        return owner is not None and (doc.get("owner") or None) == owner
    return False


def _canonical_within_limits(identity: Any, doc: Dict[str, Any]) -> bool:
    mode = getattr(identity, "workspace_access", "all")
    if mode != "all":
        if mode != "selected":
            return False
        version = doc.get("organization_schema_version", 0)
        try:
            ready = int(version) >= organization.ORGANIZATION_SCHEMA_VERSION
        except (TypeError, ValueError):
            ready = False
        if not ready:
            return False
        workspace = doc.get("workspace_slug")
        allowed_workspaces = list(getattr(identity, "allowed_workspaces", None) or [])
        if workspace is None:
            if "__unassigned__" not in allowed_workspaces or "workspace_slug" not in doc:
                return False
        elif workspace not in allowed_workspaces:
            return False

    tags = _canonical_tag_allowlist(identity)
    if tags:
        try:
            ready = int(doc.get("organization_schema_version", 0)) >= organization.ORGANIZATION_SCHEMA_VERSION
        except (TypeError, ValueError):
            ready = False
        if not ready or not (set(doc.get("tag_slugs") or []) & set(tags)):
            return False

    scopes = list(getattr(identity, "allowed_memory_scopes", None) or [])
    if scopes and (doc.get("scope") or None) not in scopes:
        return False
    if scope_acl_active(identity) and not _scope_acl_allows(identity, doc):
        return False
    return True


def _legacy_within_limits(identity: Any, doc: Dict[str, Any]) -> bool:
    projects, tags, scopes = allowlists(identity)
    if projects and (doc.get("project") or None) not in projects:
        return False
    if scopes and (doc.get("scope") or None) not in scopes:
        return False
    if tags and not (set(doc.get("tags") or []) & set(tags)):
        return False
    if scope_acl_active(identity) and not _scope_acl_allows(identity, doc):
        return False
    return True


def within_limits(identity: Any, doc: Dict[str, Any]) -> bool:
    """Whether a memory view sits inside the caller's workspace/tag/scope ACLs."""
    if _is_unrestricted(identity):
        return True
    if organization.auth_enabled():
        return _canonical_within_limits(identity, doc)
    return _legacy_within_limits(identity, doc)


def can_access(identity: Any, doc: Dict[str, Any]) -> bool:
    """Apply ownership plus workspace, tag, and scope restrictions."""
    owner = memory_owner(identity)
    if owner is not None and (doc.get("owner") or None) != owner:
        return False
    if organization.auth_enabled() and not _is_unrestricted(identity):
        memory_access = getattr(identity, "memory_access", "own")
        if memory_access not in {"own", "all"}:
            return False
        if memory_access == "own" and owner is None:
            return False
    return within_limits(identity, doc)


def assert_operation_scope(identity: Any, scope: str) -> None:
    """Raise when an authenticated principal lacks an operation capability."""
    if identity is None:
        return
    checker = getattr(identity, "has_scope", None)
    allowed = checker(scope) if callable(checker) else scope in (getattr(identity, "scopes", None) or [])
    if not allowed:
        raise AccessDenied(f"Forbidden: missing scope {scope}")


def _canonical_write_within_limits(identity: Any, values: Dict[str, Any]) -> bool:
    """Validate target fields as subsets of grants (empty tags are permitted)."""
    mode = getattr(identity, "workspace_access", "all")
    if mode != "all":
        if mode != "selected":
            return False
        try:
            ready = int(values.get("organization_schema_version", 0)) >= organization.ORGANIZATION_SCHEMA_VERSION
        except (TypeError, ValueError):
            ready = False
        if not ready:
            return False
        workspace = values.get("workspace_slug")
        allowed = list(getattr(identity, "allowed_workspaces", None) or [])
        if workspace is None:
            if "__unassigned__" not in allowed or "workspace_slug" not in values:
                return False
        elif workspace not in allowed:
            return False

    allowed_tags = _canonical_tag_allowlist(identity)
    if allowed_tags:
        try:
            ready = int(values.get("organization_schema_version", 0)) >= organization.ORGANIZATION_SCHEMA_VERSION
        except (TypeError, ValueError):
            ready = False
        requested_tags = set(values.get("tag_slugs") or [])
        if not ready or not requested_tags.issubset(set(allowed_tags)):
            return False

    allowed_scopes = list(getattr(identity, "allowed_memory_scopes", None) or [])
    if allowed_scopes and (values.get("scope") or None) not in allowed_scopes:
        return False
    return not scope_acl_active(identity) or _scope_acl_allows(identity, values)


def assert_write_allowed(identity: Any, values: Dict[str, Any]) -> None:
    """Raise ``AccessDenied`` when a create/update lands outside allowlists."""
    allowed = (
        _canonical_write_within_limits(identity, values)
        if organization.auth_enabled()
        else within_limits(identity, values)
    )
    if not allowed:
        raise AccessDenied(
            "Forbidden: workspace, scope, or tags not allowed for this principal"
        )


class MemoryAccessContext:
    """Structured, store-facing authorization context for one caller."""

    def __init__(
        self, identity: Any,
        *, scope_alternatives: Optional[Dict[str, Sequence[str]]] = None,
    ):
        self.identity = identity
        self.scope_alternatives = {
            key: tuple(values) for key, values in (scope_alternatives or {}).items()
        }

    def require(self, scope: str) -> None:
        alternatives = self.scope_alternatives.get(scope, ())
        checker = getattr(self.identity, "has_scope", None)
        if alternatives and callable(checker) and any(checker(item) for item in alternatives):
            return
        assert_operation_scope(self.identity, scope)

    def write_owner(self) -> Optional[str]:
        """Trusted owner stamp for a create by an own-only principal."""
        if getattr(self.identity, "memory_access", "own") != "own":
            return None
        owner = memory_owner(self.identity)
        if owner is None:
            raise AccessDenied("Forbidden: own-only principal has no owner identity")
        return owner

    def tag_allowlist(self) -> List[str]:
        """Tag labels/slugs permitted for tag aggregations at the store boundary."""
        if organization.auth_enabled():
            return _canonical_tag_allowlist(self.identity)
        return list(getattr(self.identity, "allowed_tags", None) or [])

    def query_constraint(self) -> Optional[Dict[str, Any]]:
        """Combined owner and ACL filter, including legacy-mode ownership."""
        constraint = memory_constraint(self.identity)
        if _is_unrestricted(self.identity):
            return constraint
        if getattr(self.identity, "memory_access", "own") != "own":
            return constraint
        owner = memory_owner(self.identity)
        owner_clause = {"owner": owner} if owner is not None else {"_id": {"$in": []}}
        return _and([owner_clause, constraint] if constraint else [owner_clause])

    def assert_access(self, doc: Dict[str, Any], *, scope: str = "memory:read") -> None:
        self.require(scope)
        if not can_access(self.identity, doc):
            raise AccessDenied("Forbidden: memory is not accessible to this principal")

    def assert_write(self, values: Dict[str, Any]) -> None:
        self.require("memory:write")
        if organization.auth_enabled() and "workspace_slug" not in values:
            # Accept the current project-compatible store API while evaluating
            # writes against canonical authorization fields.
            fields = organization.canonical_fields(
                values.get("project"), list(values.get("tags") or [])
            )
            values = {**values, **fields}
        if (
            organization.auth_enabled()
            and values.get("scope") == "project"
            and values.get("workspace_slug") is None
        ):
            raise AccessDenied("Forbidden: project-scoped memories require a workspace")
        assert_write_allowed(self.identity, values)

    def assert_filters(
        self,
        *,
        project: Optional[str] = None,
        scope: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
    ) -> None:
        """Reject explicit filters that the caller is not allowed to request."""
        if _is_unrestricted(self.identity):
            return
        projects, allowed_tags, allowed_scopes = allowlists(self.identity)
        requested_tags = list(tags or [])
        if organization.auth_enabled():
            mode = getattr(self.identity, "workspace_access", "all")
            if project and mode != "all":
                if project == "__unassigned__":
                    requested_workspace = project
                else:
                    try:
                        requested_workspace = organization.workspace_slug(project)
                    except organization.OrganizationValidationError as exc:
                        raise AccessDenied("Forbidden: invalid workspace filter") from exc
                if mode != "selected" or requested_workspace not in (
                    getattr(self.identity, "allowed_workspaces", None) or []
                ):
                    raise AccessDenied("Forbidden: workspace filter is not allowed")
            allowed_canonical_tags = _canonical_tag_allowlist(self.identity)
            if requested_tags and allowed_canonical_tags:
                try:
                    canonical_requested = organization.tag_slugs(requested_tags)
                except organization.OrganizationValidationError as exc:
                    raise AccessDenied("Forbidden: invalid tag filter") from exc
                if not set(canonical_requested).intersection(allowed_canonical_tags):
                    raise AccessDenied("Forbidden: tag filter is not allowed")
        else:
            if project and projects and project not in projects:
                raise AccessDenied("Forbidden: project filter is not allowed")
            if requested_tags and allowed_tags and not set(requested_tags).intersection(allowed_tags):
                raise AccessDenied("Forbidden: tag filter is not allowed")
        if scope and allowed_scopes and scope not in allowed_scopes:
            raise AccessDenied("Forbidden: scope filter is not allowed")


def collaboration_principal(identity: Any) -> Optional[str]:
    """A delegated API token retains its source, never its creator's identity."""
    kind = getattr(identity, "kind", None)
    token_id = getattr(identity, "token_id", None)
    if kind in {"token", "oauth"} and token_id:
        return f"token:{token_id}"
    if kind in {"user", "admin"}:
        return getattr(identity, "principal_id", None)
    return None


PROTECTED_SCOPES = {
    "read": "memory:read", "search": "memory:read", "export": "memory:read",
    "create": "memory:write", "update": "memory:write", "archive": "memory:write",
    "preview-share": "memory:write", "share": "memory:write", "delete": "memory:delete",
}


def protected_denial(access: MemoryAccessContext, operation: str, doc: dict,
                     role: Optional[str], *, legacy: bool = False) -> Optional[str]:
    """The simulator and enforcement evaluate the same immutable resource view."""
    scope = PROTECTED_SCOPES[operation]
    identity = access.identity
    principal = collaboration_principal(identity)
    if not principal:
        return "identity"
    try:
        access.assert_access(doc, scope=scope)
        if operation in {"create", "update", "preview-share", "share"}:
            access.assert_write(doc)
        if operation in {"preview-share", "share"}:
            access.require("memory:read")
    except AccessDenied:
        return "credential"
    if doc.get("archived") and operation == "search":
        return "archived"
    if legacy:
        return None
    if role not in {"viewer", "editor", "manager"}:
        return "membership"
    if role == "viewer" and scope != "memory:read":
        return "role"
    if doc.get("visibility") == "personal":
        if principal.startswith("token:") or doc.get("creator") != principal:
            return "personal"
    elif doc.get("visibility") != "shared" or operation in {"preview-share", "share"}:
        return "visibility"
    return None
