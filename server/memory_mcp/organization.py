"""Organization collections and explicitly installed indexes.

This module is intentionally not called during app startup or lazy store setup.
Organization rollout tooling must invoke ``ensure_organization_indexes`` as an
explicit operator step so index conflicts/failures are visible before dual-write.
"""

from __future__ import annotations

import os
import unicodedata
from typing import Any, Dict, List, Tuple

from pymongo import ASCENDING, DESCENDING


ORGANIZATION_SCHEMA_VERSION = 1
MAX_SLUG_LENGTH = 64


class OrganizationValidationError(ValueError):
    """A workspace or tag value cannot be normalized safely."""


def dual_write_enabled() -> bool:
    """Whether new memory writes should populate canonical organization fields."""
    return (os.environ.get("MEMORY_ORG_DUAL_WRITE", "") or "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def auth_enabled() -> bool:
    """Whether canonical workspace/tag constraints augment legacy access policy."""
    return (os.environ.get("MEMORY_ORG_AUTH", "") or "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def normalize_slug(value: str) -> str:
    """Normalize a label to a bounded lowercase Unicode kebab slug."""
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    parts: List[str] = []
    separator = False
    for char in normalized:
        if char.isalnum():
            if separator and parts:
                parts.append("-")
            parts.append(char)
            separator = False
        else:
            separator = True
    slug = "".join(parts).strip("-")[:MAX_SLUG_LENGTH].rstrip("-")
    if not slug:
        raise OrganizationValidationError("value must contain at least one letter or number")
    return slug


def workspace_slug(project: str | None) -> str | None:
    """Normalize the compatibility project value into a canonical slug."""
    if project is None or not str(project).strip():
        return None
    if str(project).strip() == "__unassigned__":
        raise OrganizationValidationError("__unassigned__ is reserved for access filters")
    return normalize_slug(str(project))


def workspace_definition(db: Any, value: str | None) -> Dict[str, Any] | None:
    """Find a workspace by canonical slug or exact legacy alias.

    Multiple alias matches are a migration/data-integrity error, never a reason
    to choose an arbitrary workspace.
    """
    raw = str(value or "").strip()
    if not raw or raw == "__unassigned__":
        return None
    candidate = workspace_slug(raw)
    collection = db["workspaces"]
    record = collection.find_one({"slug": candidate})
    if record:
        return record
    matches = list(collection.find({"aliases": raw}).limit(2))
    if len(matches) > 1:
        raise OrganizationValidationError(
            f"workspace alias is ambiguous: {raw!r}"
        )
    return matches[0] if matches else None


def resolve_workspace(
    db: Any, value: str | None, *, allow_unassigned: bool = False
) -> str | None:
    """Resolve canonical slugs and retained project aliases to one workspace key."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw == "__unassigned__":
        if allow_unassigned:
            return raw
        raise OrganizationValidationError("__unassigned__ is reserved for access filters")
    record = workspace_definition(db, raw)
    return str(record["slug"]) if record else workspace_slug(raw)


def assert_workspace_writable(db: Any, slug: str | None) -> None:
    """Reject assignments to a registered archived workspace."""
    if not slug:
        return
    record = db["workspaces"].find_one({"slug": slug})
    if record and (record.get("status") or record.get("state")) == "archived":
        raise OrganizationValidationError(f"workspace is archived: {slug}")
    if record and (record.get("status") or record.get("state")) == "removing":
        raise OrganizationValidationError(f"workspace removal is in progress: {slug}")


def archived_workspace_values(db: Any) -> Tuple[List[str], List[str]]:
    """Return canonical slugs and legacy aliases for archived workspaces."""
    slugs: List[str] = []
    projects: List[str] = []
    for record in db["workspaces"].find({"$or": [{"status": {"$in": ["archived", "removing"]}}, {"state": "archived"}]}):
        slug = str(record.get("slug") or "")
        if slug:
            slugs.append(slug)
            projects.append(slug)
        projects.extend(str(value) for value in record.get("aliases") or [] if value)
    return list(dict.fromkeys(slugs)), list(dict.fromkeys(projects))


def workspace_project_values(db: Any, value: str) -> List[str]:
    """Compatibility project values that should match a resolved workspace."""
    raw = str(value or "").strip()
    if raw == "__unassigned__":
        return []
    slug = resolve_workspace(db, raw)
    record = workspace_definition(db, raw)
    values = [slug, raw]
    if record:
        values.extend(str(alias) for alias in record.get("aliases") or [])
    return list(dict.fromkeys(v for v in values if v))


def tag_definition(db: Any, value: str) -> Dict[str, Any] | None:
    """Resolve a registered tag by canonical slug or retained raw alias."""
    raw = str(value or "").strip()
    if not raw:
        return None
    candidate = normalize_slug(raw)
    record = db["tag_definitions"].find_one({"slug": candidate})
    if record:
        return record
    matches = list(db["tag_definitions"].find({"aliases": {"$in": [raw, candidate]}}).limit(2))
    if len(matches) > 1:
        raise OrganizationValidationError(f"tag alias is ambiguous: {raw!r}")
    return matches[0] if matches else None


def resolve_tag_slugs(db: Any, tags: List[str] | None) -> List[str]:
    """Resolve known aliases to registry slugs; normalize unknown values for validation."""
    result: List[str] = []
    for raw in tags or []:
        definition = tag_definition(db, raw)
        slug = str(definition["slug"]) if definition else normalize_slug(raw)
        if slug not in result:
            result.append(slug)
    return result


def tag_slugs(tags: List[str] | None) -> List[str]:
    """Normalize/de-duplicate tags while preserving their first-seen order."""
    result: List[str] = []
    seen = set()
    for tag in tags or []:
        slug = normalize_slug(tag)
        if slug not in seen:
            seen.add(slug)
            result.append(slug)
    return result


def validate_tag_registry(db: Any, tags: List[str] | None, access: Any = None) -> List[str]:
    """Resolve tags through the registry; only tag managers may create unknown tags.

    Archived definitions remain valid on existing memories but cannot be newly
    assigned. This runs only for canonical writes, leaving legacy mode intact.
    """
    result: List[str] = []
    for raw in tags or []:
        normalized = normalize_slug(raw)
        definition = tag_definition(db, raw)
        slug = str(definition["slug"]) if definition else normalized
        if definition is None:
            identity = getattr(access, "identity", None) if access is not None else None
            checker = getattr(identity, "has_scope", None)
            if not callable(checker) or not checker("tag:manage"):
                raise OrganizationValidationError(f"unknown tag: {raw}")
            db["tag_definitions"].update_one(
                {"slug": slug},
                {"$setOnInsert": {"slug": slug, "label": str(raw).strip(), "status": "active"}},
                upsert=True,
            )
            definition = db["tag_definitions"].find_one({"slug": slug})
        if definition and ((definition.get("status") or definition.get("state")) == "archived" or definition.get("archived_at")):
            raise OrganizationValidationError(f"tag is archived: {slug}")
        if slug not in result:
            result.append(slug)
    return result


def canonical_fields(project: str | None, tags: List[str] | None) -> Dict[str, Any]:
    return {
        "workspace_slug": workspace_slug(project),
        "tag_slugs": tag_slugs(tags),
        "organization_schema_version": ORGANIZATION_SCHEMA_VERSION,
    }


# (collection, key spec, index name, options)
_ORGANIZATION_INDEXES: Tuple[Tuple[str, List[Tuple[str, int]], str, Dict[str, Any]], ...] = (
    ("workspaces", [("slug", ASCENDING)], "workspace_slug_unique", {"unique": True}),
    ("tag_definitions", [("slug", ASCENDING)], "tag_slug_unique", {"unique": True}),
    (
        "saved_views",
        [
            ("owner_principal", ASCENDING),
            ("visibility", ASCENDING),
            ("workspace_slug", ASCENDING),
            ("name", ASCENDING),
        ],
        "saved_view_owner_context_name_unique",
        {"unique": True},
    ),
    (
        "saved_views",
        [("workspace_slug", ASCENDING), ("visibility", ASCENDING), ("updated_at", DESCENDING)],
        "saved_view_workspace_updated",
        {},
    ),
    (
        "organization_operations",
        [("idempotency_key", ASCENDING)],
        "organization_operation_idempotency_unique",
        {"unique": True},
    ),
    (
        "organization_operations",
        [("state", ASCENDING), ("updated_at", ASCENDING)],
        "organization_operation_state_updated",
        {},
    ),
    (
        "schema_migrations",
        [("plan_hash", ASCENDING), ("version", ASCENDING)],
        "schema_migration_plan_version_unique",
        {"unique": True},
    ),
    (
        "schema_migrations",
        [("state", ASCENDING), ("updated_at", ASCENDING)],
        "schema_migration_state_updated",
        {},
    ),
    (
        "schema_migration_errors",
        [("plan_hash", ASCENDING), ("memory_id", ASCENDING)],
        "schema_migration_error_unique",
        {"unique": True},
    ),
    (
        "schema_migration_items",
        [("plan_hash", ASCENDING), ("memory_id", ASCENDING)],
        "schema_migration_item_unique",
        {"unique": True},
    ),
    (
        "memory_mutations",
        [("phase", ASCENDING), ("created_at", ASCENDING)],
        "memory_mutation_phase_created",
        {},
    ),
)


def ensure_organization_indexes(
    db: Any, memory_collection: str = "memories"
) -> Dict[str, List[str]]:
    """Create and verify organization indexes; safe to rerun, never best-effort.

    Raises the underlying Mongo error on any conflict. The `_id` index on
    ``memory_mutations`` is Mongo's built-in unique index and is not recreated.
    """
    created: Dict[str, List[str]] = {}
    for collection_name, keys, name, options in _ORGANIZATION_INDEXES:
        collection = db[collection_name]
        collection.create_index(keys, name=name, **options)
        created.setdefault(collection_name, []).append(name)

    memories = db[memory_collection]
    memory_indexes = (
        (
            [("workspace_slug", ASCENDING), ("archived_at", ASCENDING), ("updated_at", DESCENDING)],
            "workspace_lifecycle_updated",
        ),
        ([ ("tag_slugs", ASCENDING) ], "canonical_tag_slugs"),
        ([ ("organization_schema_version", ASCENDING) ], "organization_schema_version"),
    )
    for keys, name in memory_indexes:
        memories.create_index(keys, name=name)
        created.setdefault(memory_collection, []).append(name)

    # Verify the named indexes exist with the declared uniqueness; create_index
    # is idempotent, but this explicit check protects the rollout gate.
    for collection_name, _, name, options in _ORGANIZATION_INDEXES:
        info = db[collection_name].index_information().get(name)
        if info is None or bool(info.get("unique", False)) != bool(options.get("unique", False)):
            raise RuntimeError(f"organization index verification failed: {collection_name}.{name}")
    for _, name in memory_indexes:
        if name not in memories.index_information():
            raise RuntimeError(
                f"organization index verification failed: {memory_collection}.{name}"
            )

    return created
