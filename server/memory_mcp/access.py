"""Shared memory authorization policy for REST and remote MCP callers.

The policy is deliberately store-agnostic: callers pass a resolved identity
object (or ``None`` for the unrestricted local operator) and a memory view.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple


class AccessDenied(PermissionError):
    """The caller cannot access or write the requested memory scope."""


def memory_owner(identity: Any) -> Optional[str]:
    """Owner filter for memory queries, or ``None`` when the caller sees all."""
    if identity is None:
        return None
    resolver = getattr(identity, "memory_owner", None)
    if callable(resolver):
        return resolver()
    if getattr(identity, "kind", None) in ("admin", "user"):
        return None
    owner_key = getattr(identity, "owner_key", None)
    if owner_key is not None:
        return owner_key
    if getattr(identity, "memory_access", "own") == "own":
        return getattr(identity, "token_id", None)
    return None


def allowlists(identity: Any) -> Tuple[List[str], List[str], List[str]]:
    """Project, tag, and memory-scope allowlists for a restricted caller."""
    if identity is None or getattr(identity, "kind", None) in ("admin", "user"):
        return [], [], []
    return (
        list(getattr(identity, "allowed_projects", None) or []),
        list(getattr(identity, "allowed_tags", None) or []),
        list(getattr(identity, "allowed_memory_scopes", None) or []),
    )


def scope_acl_active(identity: Any) -> bool:
    """True when the caller opted into treating ``scope`` as an access boundary."""
    if identity is None or getattr(identity, "kind", None) in ("admin", "user"):
        return False
    return bool(getattr(identity, "scope_acl", 0))


def scope_acl_branches(identity: Any) -> Optional[List[Dict[str, Any]]]:
    """Mongo ``$or`` branches implementing the memory-scope ACL.

    Returns ``None`` when the ACL is off (so callers add no filter). When on:

    - ``global`` memories stay visible to everyone;
    - ``project`` memories require the project to be in the project allowlist
      (an empty allowlist ⇒ matches nothing, fail closed);
    - ``agent`` memories are visible only to a token of the same name;
    - ``user`` memories are visible only to their owner (the token id).
    """
    if not scope_acl_active(identity):
        return None
    projects = list(getattr(identity, "allowed_projects", None) or [])
    name = getattr(identity, "name", None)
    token_id = getattr(identity, "token_id", None)
    return [
        {"scope": "global"},
        {"scope": "project", "project": {"$in": projects}},
        {"scope": "agent", "agent": {"$in": [name] if name else []}},
        {"scope": "user", "owner": token_id},
    ]


def memory_constraint(identity: Any) -> Optional[Dict[str, Any]]:
    """Mongo match that ANDs a caller's allowlists onto list/search queries."""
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


def _scope_acl_allows(identity: Any, doc: Dict[str, Any]) -> bool:
    """Python mirror of :func:`scope_acl_branches` for point reads."""
    scope = (doc.get("scope") or "global").strip().lower()
    if scope == "global":
        return True
    if scope == "project":
        projects = list(getattr(identity, "allowed_projects", None) or [])
        return (doc.get("project") or None) in projects
    if scope == "agent":
        name = getattr(identity, "name", None)
        return name is not None and (doc.get("agent") or None) == name
    if scope == "user":
        return (doc.get("owner") or None) == getattr(identity, "token_id", None)
    return False


def within_limits(identity: Any, doc: Dict[str, Any]) -> bool:
    """Whether a memory view sits inside the caller's allowlists."""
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


def can_access(identity: Any, doc: Dict[str, Any]) -> bool:
    """Own/all visibility plus project, tag, and scope allowlists."""
    owner = memory_owner(identity)
    if owner is not None and (doc.get("owner") or None) != owner:
        return False
    return within_limits(identity, doc)


def assert_write_allowed(identity: Any, values: Dict[str, Any]) -> None:
    """Raise ``AccessDenied`` when a create/update lands outside allowlists."""
    if not within_limits(identity, values):
        raise AccessDenied(
            "Forbidden: project, scope, or tags not allowed for this token"
        )
