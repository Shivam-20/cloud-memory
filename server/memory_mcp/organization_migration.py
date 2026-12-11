"""Explicit, resumable Mongo-only organization migration.

Dry runs are read-only. Apply requires the exact deterministic dry-run hash,
never reads or writes R2, and backfills only canonical index fields using a
CAS on the source ``project`` and ``tags`` values.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from pymongo import ASCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import organization

VERSION = 1
JOB_PREFIX = "organization-v1:"
LEASE_SECONDS = 90
ERROR_SAMPLE_LIMIT = 100


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


def _build_maps(
    memories: List[Dict[str, Any]], mapping: Optional[Mapping[str, Any]] = None
) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str], Dict[str, Any]]:
    supplied = dict(mapping or {})
    unknown_sections = set(supplied) - {"projects", "tags", "memory_projects"}
    if unknown_sections:
        raise ValueError(f"unknown mapping section(s): {', '.join(sorted(unknown_sections))}")

    def mapping_section(name: str) -> Dict[str, str]:
        section = supplied.get(name) or {}
        if not isinstance(section, Mapping):
            raise ValueError(f"mapping section {name!r} must be a JSON object")
        result = dict(section)
        if any(not isinstance(key, str) or not isinstance(value, str) for key, value in result.items()):
            raise ValueError(f"mapping section {name!r} keys and values must be strings")
        return result

    supplied_projects = mapping_section("projects")
    supplied_tags = mapping_section("tags")
    supplied_memory_projects = mapping_section("memory_projects")
    project_counts: Dict[str, int] = {}
    tag_counts: Dict[str, int] = {}
    invalid: List[Dict[str, str]] = []

    for doc in memories:
        raw_project = doc.get("project")
        if raw_project is not None and not isinstance(raw_project, str):
            invalid.append({"kind": "project", "value": str(doc.get("_id")), "error": "project must be a string or null"})
        elif raw_project is not None and raw_project.strip():
            project_counts[raw_project] = project_counts.get(raw_project, 0) + 1
        raw_tags = doc.get("tags")
        if raw_tags is not None and not isinstance(raw_tags, list):
            invalid.append({"kind": "tags", "value": str(doc.get("_id")), "error": "tags must be an array or null"})
            continue
        valid_tags = set()
        for item in raw_tags or []:
            if not isinstance(item, str):
                invalid.append({"kind": "tag", "value": str(doc.get("_id")), "error": "tag values must be strings"})
                continue
            valid_tags.add(item)
        for raw in valid_tags:
            tag_counts[raw] = tag_counts.get(raw, 0) + 1

    project_groups: Dict[str, Dict[str, int]] = {}
    tag_groups: Dict[str, Dict[str, int]] = {}
    for raw, count in project_counts.items():
        try:
            target = supplied_projects.get(raw)
            slug = organization.workspace_slug(str(target)) if target is not None else organization.workspace_slug(raw)
            assert slug is not None
            project_groups.setdefault(slug, {})[raw] = count
        except organization.OrganizationValidationError as exc:
            invalid.append({"kind": "project", "value": raw, "error": str(exc)})
    for raw, count in tag_counts.items():
        try:
            target = supplied_tags.get(raw)
            slug = organization.normalize_slug(str(target)) if target is not None else organization.normalize_slug(raw)
            tag_groups.setdefault(slug, {})[raw] = count
        except organization.OrganizationValidationError as exc:
            invalid.append({"kind": "tag", "value": raw, "error": str(exc)})

    projects = {raw: slug for slug, values in project_groups.items() for raw in values}
    tags = {raw: slug for slug, values in tag_groups.items() for raw in values}
    memory_projects: Dict[str, str] = {}
    for memory_id, raw_slug in supplied_memory_projects.items():
        try:
            memory_projects[str(memory_id)] = organization.normalize_slug(str(raw_slug))
        except organization.OrganizationValidationError as exc:
            invalid.append({"kind": "memory_project", "value": str(memory_id), "error": str(exc)})

    collisions = {
        "projects": [
            {"slug": slug, "variants": sorted(values), "name": sorted(values, key=lambda v: (-values[v], v))[0]}
            for slug, values in sorted(project_groups.items()) if len(values) > 1
        ],
        "tags": [
            {"slug": slug, "variants": sorted(values), "label": sorted(values, key=lambda v: (-values[v], v))[0]}
            for slug, values in sorted(tag_groups.items()) if len(values) > 1
        ],
    }
    workspace_names = {
        slug: sorted(values, key=lambda value: (-values[value], value))[0]
        for slug, values in project_groups.items()
    }
    tag_labels = {
        slug: sorted(values, key=lambda value: (-values[value], value))[0]
        for slug, values in tag_groups.items()
    }
    return projects, tags, memory_projects, {
        "invalid_values": sorted(invalid, key=lambda item: (item["kind"], item["value"])),
        "collisions": collisions,
        "workspace_names": workspace_names,
        "tag_labels": tag_labels,
        "raw_project_counts": project_counts,
        "raw_tag_counts": tag_counts,
    }


def _snapshot_rows(db: Any, memory_collection: str) -> List[Dict[str, Any]]:
    projection = {
        "project": 1, "tags": 1, "scope": 1, "archived_at": 1,
        "workspace_slug": 1, "tag_slugs": 1, "organization_schema_version": 1,
    }
    return list(db[memory_collection].find({}, projection).sort("_id", ASCENDING))


def _acl_snapshot(db: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for collection_name in ("api_tokens", "oauth_codes", "oauth_tokens"):
        for doc in db[collection_name].find(
            {}, {"allowed_projects": 1, "allowed_tags": 1, "allowed_memory_scopes": 1, "memory_access": 1}
        ):
            rows.append({
                "collection": collection_name,
                "id": str(doc.get("_id", "")),
                "memory_access": doc.get("memory_access", "all"),
                "allowed_projects": doc.get("allowed_projects") or [],
                "allowed_tags": doc.get("allowed_tags") or [],
                "allowed_memory_scopes": doc.get("allowed_memory_scopes") or [],
            })
    return sorted(rows, key=lambda row: (row["collection"], row["id"]))


def dry_run(
    db: Any,
    memory_collection: str = "memories",
    mapping: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Analyze current records and return a deterministic, read-only plan."""
    memories = _snapshot_rows(db, memory_collection)
    projects, tags, memory_projects, analysis = _build_maps(memories, mapping)
    aliases = dict(mapping or {})
    unresolved: List[Dict[str, str]] = []
    statuses = {"active": 0, "archived": 0}
    for doc in memories:
        status = "archived" if doc.get("archived_at") is not None else "active"
        statuses[status] += 1
        if doc.get("scope") == "project" and not str(doc.get("project") or "").strip():
            target = memory_projects.get(str(doc["_id"]))
            if not target:
                unresolved.append({"id": str(doc["_id"]), "reason": "project-scoped memory has no project/workspace"})
    high_water = str(memories[-1]["_id"]) if memories else None
    acl_rows = _acl_snapshot(db)
    acl_changes = []
    for row in acl_rows:
        values = row["allowed_projects"]
        if not isinstance(values, list):
            analysis["invalid_values"].append({"kind": "principal_project", "value": row["id"], "error": "allowed_projects must be an array"})
            continue
        if not isinstance(row["allowed_tags"], list):
            analysis["invalid_values"].append({"kind": "principal_tag", "value": row["id"], "error": "allowed_tags must be an array"})
            continue
        normalized = []
        normalized_tags = []
        for value in values:
            if not isinstance(value, str):
                analysis["invalid_values"].append({"kind": "principal_project", "value": row["id"], "error": "project ACL values must be strings"})
                continue
            try:
                slug = projects.get(value) or organization.workspace_slug(value)
                if slug is None:
                    raise organization.OrganizationValidationError("empty project ACL value")
                normalized.append(slug)
            except organization.OrganizationValidationError as exc:
                analysis["invalid_values"].append({"kind": "principal_project", "value": str(value), "error": str(exc)})
        for value in row["allowed_tags"]:
            if not isinstance(value, str):
                analysis["invalid_values"].append({"kind": "principal_tag", "value": row["id"], "error": "tag ACL values must be strings"})
                continue
            try:
                normalized_tags.append(tags.get(value) or organization.normalize_slug(value))
            except organization.OrganizationValidationError as exc:
                analysis["invalid_values"].append({"kind": "principal_tag", "value": str(value), "error": str(exc)})
        if normalized != values or normalized_tags != row["allowed_tags"]:
            acl_changes.append({
                **row,
                "allowed_workspaces": normalized,
                "allowed_tag_slugs": list(dict.fromkeys(normalized_tags)),
            })

    raw_fingerprint = [
        {
            "id": str(doc["_id"]),
            "project_present": "project" in doc,
            "project": doc.get("project"),
            "tags_present": "tags" in doc,
            "tags": doc.get("tags"),
            "scope": doc.get("scope"),
            "archived": doc.get("archived_at") is not None,
        }
        for doc in memories
    ]
    hash_payload = {
        "version": VERSION,
        "memory_collection": memory_collection,
        "rows": raw_fingerprint,
        "mapping": aliases,
        "acl": acl_rows,
    }
    plan_hash = hashlib.sha256(_canonical_json(hash_payload).encode("utf-8")).hexdigest()
    canonical_mismatches = 0
    for doc in memories:
        try:
            expected = _backfill_fields(
                doc,
                {"project_map": projects, "tag_map": tags},
                {"memory_projects": (mapping or {}).get("memory_projects", {})},
            )
        except organization.OrganizationValidationError:
            continue
        if (
            doc.get("workspace_slug") != expected["workspace_slug"]
            or list(doc.get("tag_slugs") or []) != expected["tag_slugs"]
        ):
            canonical_mismatches += 1
    return {
        "plan_hash": plan_hash,
        "version": VERSION,
        "memory_collection": memory_collection,
        "memories": len(memories),
        "status_counts": statuses,
        "high_water_id": high_water,
        "project_map": dict(sorted(projects.items())),
        "tag_map": dict(sorted(tags.items())),
        "memory_projects": dict(sorted(memory_projects.items())),
        "workspace_names": analysis["workspace_names"],
        "tag_labels": analysis["tag_labels"],
        "collisions": analysis["collisions"],
        "invalid_values": sorted(analysis["invalid_values"], key=lambda item: (item["kind"], item["value"])),
        "unresolved": sorted(unresolved, key=lambda item: item["id"]),
        "acl_changes": acl_changes,
        "mapping_template": {
            "projects": dict(sorted(projects.items())),
            "tags": dict(sorted(tags.items())),
            "memory_projects": {item["id"]: "" for item in unresolved},
        },
        "existing_canonical_mismatches": canonical_mismatches,
    }


def _ensure_definitions(db: Any, plan: Dict[str, Any], now: datetime) -> None:
    projects = plan["project_map"]
    tags = plan["tag_map"]
    # Preserve the existing registry's user-authored fields. New definitions
    # use deterministic names/labels derived from the reviewed plan.
    project_slugs = set(projects.values()) | set(plan["memory_projects"].values())
    for slug in sorted(project_slugs):
        variants = sorted(raw for raw, mapped in projects.items() if mapped == slug)
        display_name = plan["workspace_names"].get(slug, slug)
        db.workspaces.update_one(
            {"slug": slug},
            {"$setOnInsert": {
                "slug": slug, "aliases": variants, "name": display_name,
                "description": "", "color": "blue", "icon": "folder",
                "status": "active", "pinned_tags": [], "default_tags": [],
                "default_scope": None, "default_view_id": None,
                "created_at": now, "updated_at": now,
                "created_by": "organization-migration", "updated_by": "organization-migration",
            }},
            upsert=True,
        )
        for raw in variants:
            db.workspaces.update_one({"slug": slug}, {"$addToSet": {"aliases": raw}})
    for raw, slug in tags.items():
        db.tag_definitions.update_one(
            {"slug": slug},
            {"$setOnInsert": {
                "slug": slug, "label": plan["tag_labels"].get(slug, raw), "description": "", "color": None,
                "aliases": sorted({raw}), "archived_at": None,
                "created_at": now, "updated_at": now,
            }},
            upsert=True,
        )
        db.tag_definitions.update_one({"slug": slug}, {"$addToSet": {"aliases": raw}})


def _backfill_fields(doc: Dict[str, Any], plan: Dict[str, Any], mapping: Mapping[str, Any]) -> Dict[str, Any]:
    project = doc.get("project")
    workspace = plan["project_map"].get(str(project)) if project is not None else None
    if project is not None and workspace is None:
        workspace = organization.workspace_slug(str(project))
    requested_workspace = (mapping.get("memory_projects") or {}).get(str(doc["_id"]))
    if requested_workspace is not None:
        workspace = organization.workspace_slug(str(requested_workspace))
    tags = []
    for tag in doc.get("tags") or []:
        raw_tag = str(tag)
        tags.append(plan["tag_map"].get(raw_tag) or organization.normalize_slug(raw_tag))
    deduped = list(dict.fromkeys(tags))
    return {
        "workspace_slug": workspace,
        "tag_slugs": deduped,
        "organization_schema_version": organization.ORGANIZATION_SCHEMA_VERSION,
    }


def _checkpoint_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Store only fields needed to resume; keep verbose reports in the dry-run output."""
    return {
        key: plan[key]
        for key in (
            "plan_hash", "memory_collection", "high_water_id", "memories",
            "project_map", "tag_map", "memory_projects", "workspace_names", "tag_labels",
        )
    }


def _acquire_job(db: Any, job_id: str) -> Optional[str]:
    now = _utcnow()
    token = uuid.uuid4().hex
    job = db.schema_migrations.find_one_and_update(
        {
            "_id": job_id,
            "state": {"$in": ["pending", "running", "failed"]},
            "$or": [{"lease_until": {"$lte": now}}, {"lease_until": {"$exists": False}}],
        },
        {"$set": {"lease_token": token, "lease_until": now + timedelta(seconds=LEASE_SECONDS), "updated_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    return token if job else None


def _snapshot_worklist(
    db: Any,
    plan: Dict[str, Any],
    plan_hash: str,
    mapping: Mapping[str, Any],
    rows: List[Dict[str, Any]],
) -> int:
    """Freeze one bounded source batch so random new IDs cannot shift the cursor."""
    items = db["schema_migration_items"]
    count = 0
    for doc in rows:
        memory_id = str(doc["_id"])
        item = {
            "_id": f"{plan_hash}:{memory_id}",
            "plan_hash": plan_hash,
            "memory_id": memory_id,
            "project_present": "project" in doc,
            "project": doc.get("project"),
            "tags_present": "tags" in doc,
            "tags": doc.get("tags"),
            "set_fields": _backfill_fields(doc, plan, mapping),
        }
        existing = items.find_one({"plan_hash": plan_hash, "memory_id": memory_id})
        if existing:
            if any(existing.get(field) != item.get(field) for field in (
                "project_present", "project", "tags_present", "tags", "set_fields"
            )):
                raise ValueError(f"approved source snapshot changed for memory {memory_id}")
        else:
            try:
                items.insert_one(item)
            except DuplicateKeyError:
                existing = items.find_one({"plan_hash": plan_hash, "memory_id": memory_id})
                if not existing or any(existing.get(field) != item.get(field) for field in (
                    "project_present", "project", "tags_present", "tags", "set_fields"
                )):
                    raise ValueError(f"approved source snapshot changed for memory {memory_id}")
        count += 1
    return count


def _cas_backfill_memory(
    db: Any, collection_name: str, item: Mapping[str, Any], plan: Dict[str, Any], mapping: Mapping[str, Any]
) -> bool:
    """CAS original fields; reread/recompute once if a concurrent writer wins."""
    collection = db[collection_name]
    memory_id = item["memory_id"]

    def cas_for(source: Mapping[str, Any]) -> Dict[str, Any]:
        query: Dict[str, Any] = {"_id": memory_id}
        query["project"] = (
            {"$exists": True, "$eq": source.get("project")}
            if "project" in source else {"$exists": False}
        )
        query["tags"] = (
            {"$exists": True, "$eq": source.get("tags")}
            if "tags" in source else {"$exists": False}
        )
        return query

    initial = {
        "_id": memory_id,
        **({"project": item.get("project")} if item.get("project_present") else {}),
        **({"tags": item.get("tags", [])} if item.get("tags_present") else {}),
    }
    result = collection.update_one(cas_for(initial), {"$set": item["set_fields"]})
    if result.matched_count:
        return bool(result.modified_count)

    live = collection.find_one({"_id": memory_id})
    if live is None:
        raise RuntimeError("memory was deleted during backfill")
    fields = _backfill_fields(live, plan, mapping)
    if live.get("scope") == "project" and fields["workspace_slug"] is None:
        raise RuntimeError("project-scoped source changed to an unresolved workspace; run dry-run again")
    if (
        live.get("organization_schema_version", 0) >= organization.ORGANIZATION_SCHEMA_VERSION
        and live.get("workspace_slug") == fields["workspace_slug"]
        and list(live.get("tag_slugs") or []) == fields["tag_slugs"]
    ):
        return False  # dual-write already normalized the concurrent edit

    known_workspaces = set(plan["project_map"].values()) | set(plan["memory_projects"].values())
    known_tags = set(plan["tag_map"].values())
    if fields["workspace_slug"] not in known_workspaces and fields["workspace_slug"] is not None:
        raise RuntimeError("source changed to an unmapped workspace; run dry-run again")
    if not set(fields["tag_slugs"]).issubset(known_tags):
        raise RuntimeError("source changed to an unmapped tag; run dry-run again")
    retried = collection.update_one(cas_for(live), {"$set": fields})
    if not retried.matched_count:
        raise RuntimeError("source project/tags changed again during backfill")
    return bool(retried.modified_count)


def _migrate_acl_workspaces(db: Any, plan: Dict[str, Any]) -> None:
    """Add canonical workspace ACL fields while retaining legacy project ACLs."""
    for collection_name in ("api_tokens", "oauth_codes", "oauth_tokens"):
        collection = db[collection_name]
        for doc in collection.find({}, {"allowed_projects": 1, "allowed_tags": 1}):
            allowed_workspaces = []
            for project in doc.get("allowed_projects") or []:
                slug = plan["project_map"].get(str(project))
                if slug is None:
                    slug = organization.workspace_slug(str(project))
                if slug is None:
                    raise organization.OrganizationValidationError("empty project ACL value")
                if slug not in allowed_workspaces:
                    allowed_workspaces.append(slug)
            allowed_tags = []
            for tag in doc.get("allowed_tags") or []:
                slug = plan["tag_map"].get(str(tag)) or organization.normalize_slug(str(tag))
                if slug not in allowed_tags:
                    allowed_tags.append(slug)
            collection.update_one(
                {"_id": doc["_id"]},
                {"$set": {
                    "allowed_workspaces": allowed_workspaces,
                    "allowed_tag_slugs": allowed_tags,
                }},
            )


def apply(
    db: Any,
    plan_hash: str,
    memory_collection: str = "memories",
    mapping: Optional[Mapping[str, Any]] = None,
    batch_size: int = 100,
) -> Dict[str, Any]:
    """Start/resume a dry-run-approved Mongo-only backfill, one bounded batch."""
    job_id = f"{JOB_PREFIX}{plan_hash}"
    existing_job = db.schema_migrations.find_one({"_id": job_id})
    resuming_ready_snapshot = bool(existing_job and existing_job.get("snapshot_ready"))
    if resuming_ready_snapshot:
        plan = existing_job["plan"]
        mapping = existing_job.get("mapping") or {}
    else:
        plan = dry_run(db, memory_collection, mapping)
    if plan["plan_hash"] != plan_hash:
        raise ValueError("plan hash does not match current data and mapping; run dry-run again")
    if not resuming_ready_snapshot:
        if plan["unresolved"]:
            raise ValueError("unresolved project-scoped memories require explicit memory_projects mappings")
        if plan["invalid_values"]:
            raise ValueError("invalid project/tag values require explicit mapping before apply")
    if not 1 <= int(batch_size) <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")

    from .organization import ensure_organization_indexes

    ensure_organization_indexes(db, memory_collection)
    now = _utcnow()
    try:
        db.schema_migrations.update_one(
            {"_id": job_id},
            {"$setOnInsert": {
            "plan_hash": plan_hash, "version": VERSION, "memory_collection": memory_collection,
            "state": "pending", "phase": "snapshot", "cursor": None, "snapshot_cursor": None,
            "high_water_id": plan["high_water_id"],
            "processed": 0, "updated": 0, "errors": 0, "snapshot_items": 0,
            "created_at": now, "updated_at": now,
                "mapping": dict(mapping or {}), "plan": _checkpoint_plan(plan), "snapshot_ready": False,
            }},
            upsert=True,
        )
    except DuplicateKeyError:
        # Concurrent first-time callers race only on the deterministic job _id;
        # the atomic lease below selects exactly one worker.
        pass
    existing = db.schema_migrations.find_one({"_id": job_id}) or {}
    if existing.get("state") == "complete":
        return {"job_id": job_id, "state": "complete", "busy": False, "processed": 0, "updated": 0, "errors": existing.get("errors", 0)}
    token = _acquire_job(db, job_id)
    if token is None:
        existing = db.schema_migrations.find_one({"_id": job_id}) or {}
        return {"job_id": job_id, "state": existing.get("state", "busy"), "busy": True}

    try:
        if not (db.schema_migrations.find_one({"_id": job_id}) or {}).get("snapshot_ready"):
            _ensure_definitions(db, plan, now)
        job = db.schema_migrations.find_one({"_id": job_id, "lease_token": token})
        cursor = job.get("cursor")
        if not job.get("snapshot_ready"):
            snapshot_query: Dict[str, Any] = {}
            if job.get("snapshot_cursor") is not None:
                snapshot_query["_id"] = {"$gt": job["snapshot_cursor"]}
                if plan["high_water_id"] is not None:
                    snapshot_query["_id"]["$lte"] = plan["high_water_id"]
            elif plan["high_water_id"] is not None:
                snapshot_query["_id"] = {"$lte": plan["high_water_id"]}
            snapshot_batch = list(
                db[memory_collection].find(snapshot_query).sort("_id", ASCENDING).limit(int(batch_size))
            )
            snapshot_count = _snapshot_worklist(db, plan, plan_hash, mapping or {}, snapshot_batch)
            snapshot_cursor = str(snapshot_batch[-1]["_id"]) if snapshot_batch else job.get("snapshot_cursor")
            if snapshot_batch:
                db.schema_migrations.update_one(
                    {"_id": job_id, "lease_token": token},
                    {"$set": {
                        "snapshot_cursor": snapshot_cursor,
                        "updated_at": _utcnow(),
                    }, "$inc": {"snapshot_items": snapshot_count}},
                )
            more_query: Dict[str, Any] = {}
            if snapshot_cursor is not None:
                more_query["_id"] = {"$gt": snapshot_cursor}
                if plan["high_water_id"] is not None:
                    more_query["_id"]["$lte"] = plan["high_water_id"]
            elif plan["high_water_id"] is not None:
                more_query["_id"] = {"$lte": plan["high_water_id"]}
            has_more = bool(
                snapshot_batch
                and db[memory_collection].find_one(more_query, {"_id": 1})
            )
            if has_more:
                db.schema_migrations.update_one(
                    {"_id": job_id, "lease_token": token},
                    {"$set": {"state": "running", "phase": "snapshot", "lease_until": _utcnow()}},
                )
                return {
                    "job_id": job_id, "state": "running", "phase": "snapshot",
                    "snapshot_items": snapshot_count, "snapshot_cursor": snapshot_cursor,
                    "high_water_id": plan["high_water_id"],
                }
            current_plan = dry_run(db, memory_collection, mapping)
            if current_plan["plan_hash"] != plan_hash:
                raise ValueError("source data changed while preparing migration snapshot; run dry-run again")
            db.schema_migrations.update_one(
                {"_id": job_id, "lease_token": token},
                {"$set": {"snapshot_ready": True, "phase": "backfill", "updated_at": _utcnow()}},
            )
        item_query: Dict[str, Any] = {"plan_hash": plan_hash}
        if cursor is not None:
            item_query["memory_id"] = {"$gt": cursor}
        batch = list(
            db["schema_migration_items"].find(item_query).sort("memory_id", ASCENDING).limit(int(batch_size))
        )
        errors = 0
        updated = 0
        error_coll = db["schema_migration_errors"]
        for item in batch:
            memory_id = item["memory_id"]
            try:
                if _cas_backfill_memory(db, memory_collection, item, plan, mapping or {}):
                    updated += 1
                error_coll.delete_one({"plan_hash": plan_hash, "memory_id": memory_id})
            except Exception as exc:  # persist per-record error; continue bounded batch
                errors += 1
                error_coll.update_one(
                    {"plan_hash": plan_hash, "memory_id": memory_id},
                    {"$set": {"plan_hash": plan_hash, "memory_id": memory_id, "error": str(exc), "updated_at": _utcnow()}},
                    upsert=True,
                )
        last_id = batch[-1]["memory_id"] if batch else cursor
        next_state = (
            "failed" if errors else
            "complete" if not batch or len(batch) < int(batch_size) else
            "running"
        )
        next_cursor = cursor if errors else last_id
        if next_state == "complete":
            _migrate_acl_workspaces(db, plan)
        db.schema_migrations.update_one(
            {"_id": job_id, "lease_token": token},
            {"$set": {
                "cursor": next_cursor, "state": next_state,
                "phase": "complete" if next_state == "complete" else "backfill",
                "lease_until": _utcnow(),
                "updated_at": _utcnow(),
            }, "$inc": {"processed": len(batch), "updated": updated, "errors": errors}},
        )
        job = db.schema_migrations.find_one({"_id": job_id}) or {}
        return {"job_id": job_id, "state": job.get("state"), "processed": len(batch), "updated": updated, "errors": errors, "cursor": job.get("cursor"), "high_water_id": job.get("high_water_id")}
    except Exception:
        current = db.schema_migrations.find_one({"_id": job_id, "lease_token": token}) or {}
        db.schema_migrations.update_one(
            {"_id": job_id, "lease_token": token},
            {"$set": {
                "state": "failed", "phase": current.get("phase", "backfill"),
                "lease_until": _utcnow(), "updated_at": _utcnow(),
            }},
        )
        raise


def resume(db: Any, job_id: str, batch_size: int = 100) -> Dict[str, Any]:
    job = db.schema_migrations.find_one({"_id": job_id})
    if not job or not job.get("plan_hash"):
        raise ValueError(f"unknown organization migration job: {job_id}")
    # The hash binds the original source snapshot and mapping. Recompute using
    # the current snapshot only for integrity; apply() performs the exact check.
    return apply(
        db,
        job["plan_hash"],
        job.get("memory_collection", "memories"),
        mapping=job.get("mapping") or {},
        batch_size=batch_size,
    )


def _shadow_parity(
    db: Any, memories: List[Dict[str, Any]], plan: Dict[str, Any], mapping: Mapping[str, Any]
) -> Dict[str, Any]:
    workspace_mismatches = 0
    tag_mismatches = 0
    workspace_status_mismatches = {"active": 0, "archived": 0}
    tag_status_mismatches = {"active": 0, "archived": 0}
    workspace_counts: Dict[str, Dict[str, Dict[str, int]]] = {}
    tag_counts: Dict[str, Dict[str, Dict[str, int]]] = {}
    workspace_slugs = set(plan["project_map"].values()) | set(plan["memory_projects"].values())
    tag_slugs = set(plan["tag_map"].values())
    for doc in memories:
        try:
            if doc.get("project") is not None:
                slug = organization.workspace_slug(str(doc["project"]))
                if slug:
                    workspace_slugs.add(slug)
            tag_slugs.update(organization.tag_slugs(doc.get("tags") or []))
        except organization.OrganizationValidationError:
            continue
    for slug in workspace_slugs:
        legacy_ids = set()
        canonical_ids = set()
        for doc in memories:
            try:
                fields = _backfill_fields(doc, plan, mapping)
            except organization.OrganizationValidationError:
                continue
            if fields["workspace_slug"] == slug:
                legacy_ids.add(str(doc["_id"]))
            if doc.get("workspace_slug") == slug:
                canonical_ids.add(str(doc["_id"]))
        workspace_mismatches += int(legacy_ids != canonical_ids)
        for status in workspace_status_mismatches:
            legacy_status_ids = {
                str(doc["_id"]) for doc in memories
                if (doc.get("archived_at") is not None) == (status == "archived")
                and _backfill_fields(doc, plan, mapping).get("workspace_slug") == slug
            }
            canonical_status_ids = {
                str(doc["_id"]) for doc in memories
                if (doc.get("archived_at") is not None) == (status == "archived")
                and doc.get("workspace_slug") == slug
            }
            workspace_status_mismatches[status] += int(legacy_status_ids != canonical_status_ids)
            workspace_counts.setdefault(slug, {})[status] = {
                "legacy": len(legacy_status_ids), "canonical": len(canonical_status_ids)
            }
    for slug in tag_slugs:
        legacy_ids = set()
        canonical_ids = set()
        for doc in memories:
            try:
                fields = _backfill_fields(doc, plan, mapping)
            except organization.OrganizationValidationError:
                continue
            if slug in fields["tag_slugs"]:
                legacy_ids.add(str(doc["_id"]))
            if slug in (doc.get("tag_slugs") or []):
                canonical_ids.add(str(doc["_id"]))
        tag_mismatches += int(legacy_ids != canonical_ids)
        for status in tag_status_mismatches:
            legacy_status_ids = {
                str(doc["_id"]) for doc in memories
                if (doc.get("archived_at") is not None) == (status == "archived")
                and slug in _backfill_fields(doc, plan, mapping).get("tag_slugs", [])
            }
            canonical_status_ids = {
                str(doc["_id"]) for doc in memories
                if (doc.get("archived_at") is not None) == (status == "archived")
                and slug in (doc.get("tag_slugs") or [])
            }
            tag_status_mismatches[status] += int(legacy_status_ids != canonical_status_ids)
            tag_counts.setdefault(slug, {})[status] = {
                "legacy": len(legacy_status_ids), "canonical": len(canonical_status_ids)
            }

    acl_mismatches = 0
    for collection_name in ("api_tokens", "oauth_codes", "oauth_tokens"):
        for doc in db[collection_name].find(
            {}, {"allowed_projects": 1, "allowed_workspaces": 1, "allowed_tags": 1, "allowed_tag_slugs": 1}
        ):
            legacy_workspaces = []
            legacy_tags = []
            try:
                for project in doc.get("allowed_projects") or []:
                    legacy_workspaces.append(
                        plan["project_map"].get(str(project))
                        or organization.workspace_slug(str(project))
                    )
                for tag in doc.get("allowed_tags") or []:
                    legacy_tags.append(
                        plan["tag_map"].get(str(tag)) or organization.normalize_slug(str(tag))
                    )
            except organization.OrganizationValidationError:
                acl_mismatches += 1
                continue
            if (
                list(dict.fromkeys(legacy_workspaces)) != list(doc.get("allowed_workspaces") or [])
                or list(dict.fromkeys(legacy_tags)) != list(doc.get("allowed_tag_slugs") or [])
            ):
                acl_mismatches += 1
    return {
        "workspace_query_mismatches": workspace_mismatches,
        "tag_query_mismatches": tag_mismatches,
        "workspace_status_query_mismatches": workspace_status_mismatches,
        "tag_status_query_mismatches": tag_status_mismatches,
        "workspace_counts": workspace_counts,
        "tag_counts": tag_counts,
        "acl_mismatches": acl_mismatches,
    }


def verify(db: Any, job_id: str) -> Dict[str, Any]:
    """Compare canonical fields against recomputed legacy values (shadow gate)."""
    job = db.schema_migrations.find_one({"_id": job_id})
    if not job:
        raise ValueError(f"unknown organization migration job: {job_id}")
    memory_collection = job.get("memory_collection", "memories")
    memories = _snapshot_rows(db, memory_collection)
    mapping = job.get("mapping") or {}
    plan = dry_run(db, memory_collection, mapping)
    missing: List[str] = []
    drift: List[str] = []
    for doc in memories:
        if doc.get("organization_schema_version", 0) < organization.ORGANIZATION_SCHEMA_VERSION:
            missing.append(str(doc["_id"]))
            continue
        try:
            expected = _backfill_fields(doc, plan, mapping)
        except organization.OrganizationValidationError:
            drift.append(str(doc["_id"]))
            continue
        if (
            doc.get("workspace_slug") != expected["workspace_slug"]
            or list(doc.get("tag_slugs") or []) != expected["tag_slugs"]
        ):
            drift.append(str(doc["_id"]))
    parity = _shadow_parity(db, memories, plan, mapping)
    return {
        "job_id": job_id,
        "state": job.get("state"),
        "memories_checked": len(memories),
        "shadow_parity": parity,
        "canonical_missing": len(missing),
        "canonical_mismatch": len(drift),
        "missing_ids": missing[:ERROR_SAMPLE_LIMIT],
        "mismatch_ids": drift[:ERROR_SAMPLE_LIMIT],
        "ready": (
            job.get("state") == "complete"
            and not missing
            and not drift
            and parity["workspace_query_mismatches"] == 0
            and parity["tag_query_mismatches"] == 0
            and parity["acl_mismatches"] == 0
            and not any(parity["workspace_status_query_mismatches"].values())
            and not any(parity["tag_status_query_mismatches"].values())
        ),
    }
