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
    return parts or None


def within_limits(identity: Any, doc: Dict[str, Any]) -> bool:
    """Whether a memory view sits inside the caller's allowlists."""
    projects, tags, scopes = allowlists(identity)
    if projects and (doc.get("project") or None) not in projects:
        return False
    if scopes and (doc.get("scope") or None) not in scopes:
        return False
    if tags and not (set(doc.get("tags") or []) & set(tags)):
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
