"""Dry-run, resumable organization backfill, and parity gate tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from memory_mcp import mongo_db, organization_migration as migration


def _memory(db, memory_id, *, project, tags, scope="global", archived_at=None):
    db.memories.insert_one({
        "_id": memory_id,
        "project": project,
        "tags": tags,
        "scope": scope,
        "archived_at": archived_at,
        "content": "never touched by the organization backfill",
        "r2_etag": f"etag-{memory_id}",
    })


def test_dry_run_is_deterministic_and_read_only() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="My App", tags=["API", "api"])
    _memory(db, "m2", project="my-app", tags=["Api", "backend"], archived_at=datetime.now(timezone.utc))
    _memory(db, "m3", project=None, tags=["---"], scope="project")

    before = list(db.memories.find().sort("_id", 1))
    first = migration.dry_run(db)
    second = migration.dry_run(db)
    after = list(db.memories.find().sort("_id", 1))

    assert first["plan_hash"] == second["plan_hash"]
    assert first["status_counts"] == {"active": 2, "archived": 1}
    assert first["project_map"] == {"My App": "my-app", "my-app": "my-app"}
    assert first["collisions"]["projects"][0]["name"] == "My App"
    assert first["unresolved"] == [{"id": "m3", "reason": "project-scoped memory has no project/workspace"}]
    assert first["invalid_values"][0]["value"] == "---"
    assert first["mapping_template"]["memory_projects"] == {"m3": ""}
    assert before == after
    assert db.list_collection_names() == ["memories"]


def test_dry_run_hash_changes_if_source_changes() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="Alpha", tags=["one"])
    before = migration.dry_run(db)["plan_hash"]
    db.memories.update_one({"_id": "m1"}, {"$set": {"tags": ["two"]}})
    assert migration.dry_run(db)["plan_hash"] != before


def test_apply_requires_approved_hash_and_resumes_batches() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="Alpha Team", tags=["One"])
    _memory(db, "m2", project="Beta", tags=["Two"], archived_at=datetime.now(timezone.utc))
    _memory(db, "m3", project=None, tags=["One"], scope="project")
    mapping = {"memory_projects": {"m3": "Special"}}
    plan = migration.dry_run(db, mapping=mapping)

    with pytest.raises(ValueError, match="plan hash"):
        migration.apply(db, "not-approved", mapping=mapping)

    first = migration.apply(db, plan["plan_hash"], mapping=mapping, batch_size=1)
    assert first["state"] == "running"
    done = first
    while done["state"] == "running":
        done = migration.resume(db, first["job_id"], batch_size=1)
    assert done["state"] == "complete"

    docs = {doc["_id"]: doc for doc in db.memories.find()}
    assert docs["m1"]["workspace_slug"] == "alpha-team"
    assert docs["m1"]["tag_slugs"] == ["one"]
    assert docs["m3"]["workspace_slug"] == "special"
    assert docs["m3"]["organization_schema_version"] == 1
    assert docs["m1"]["content"] == "never touched by the organization backfill"
    assert docs["m1"]["r2_etag"] == "etag-m1"
    assert db.workspaces.find_one({"slug": "alpha-team"})["name"] == "Alpha Team"
    assert db.tag_definitions.find_one({"slug": "one"})["label"] == "One"
    verification = migration.verify(db, first["job_id"])
    assert verification["ready"] is True
    parity = verification["shadow_parity"]
    assert parity["workspace_query_mismatches"] == 0
    assert parity["tag_query_mismatches"] == 0
    assert parity["acl_mismatches"] == 0
    assert parity["workspace_status_query_mismatches"] == {"active": 0, "archived": 0}
    assert parity["tag_status_query_mismatches"] == {"active": 0, "archived": 0}
    assert parity["workspace_counts"]["alpha-team"]["active"] == {"legacy": 1, "canonical": 1}
    assert parity["workspace_counts"]["beta"]["archived"] == {"legacy": 1, "canonical": 1}
    assert parity["tag_counts"]["one"]["active"] == {"legacy": 2, "canonical": 2}
    assert migration.apply(db, plan["plan_hash"], mapping=mapping)["state"] == "complete"


def test_resume_uses_frozen_worklist_when_new_dual_written_memory_arrives() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="Alpha", tags=["tag"])
    _memory(db, "m2", project="Beta", tags=[])
    plan = migration.dry_run(db)
    first = migration.apply(db, plan["plan_hash"], batch_size=1)
    assert first["state"] == "running"
    snapshot_complete = migration.resume(db, first["job_id"], batch_size=1)
    assert db.schema_migrations.find_one({"_id": first["job_id"]})["snapshot_ready"] is True

    # Simulate a newer writer using dual-write after the approved snapshot.
    _memory(db, "a-new", project="Gamma", tags=["fresh"])
    db.memories.update_one(
        {"_id": "a-new"},
        {"$set": {
            "workspace_slug": "gamma",
            "tag_slugs": ["fresh"],
            "organization_schema_version": 1,
        }},
    )
    result = snapshot_complete
    while result["state"] == "running":
        result = migration.resume(db, first["job_id"], batch_size=1)
    assert result["state"] == "complete"
    assert db.memories.find_one({"_id": "m2"})["workspace_slug"] == "beta"
    assert migration.verify(db, first["job_id"])["ready"] is True


def test_migration_lease_rejects_a_second_worker() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="Alpha", tags=[])
    plan = migration.dry_run(db)
    first = migration.apply(db, plan["plan_hash"], batch_size=1)
    assert first["state"] == "running"
    db.schema_migrations.update_one(
        {"_id": first["job_id"]},
        {"$set": {"lease_until": datetime.now(timezone.utc) + timedelta(days=1)}},
    )

    second = migration.resume(db, first["job_id"], batch_size=1)

    assert second["busy"] is True
    assert second["state"] == "running"


def test_backfill_cas_miss_is_durable_and_resumable(monkeypatch) -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="Alpha", tags=["one"])
    plan = migration.dry_run(db)
    original_update = db.memories.update_one
    injected = False

    def race_update(query, update, *args, **kwargs):
        nonlocal injected
        if not injected and isinstance(query.get("project"), dict) and "$eq" in query["project"]:
            injected = True
            original_update({"_id": query["_id"]}, {"$set": {"project": "Concurrent change"}})
        return original_update(query, update, *args, **kwargs)

    monkeypatch.setattr(db.memories, "update_one", race_update)
    failed = migration.apply(db, plan["plan_hash"])
    assert failed["state"] == "failed"
    assert failed["errors"] == 1
    error = db.schema_migration_errors.find_one({"plan_hash": plan["plan_hash"], "memory_id": "m1"})
    assert error and "changed to an unmapped workspace" in error["error"]

    original_update({"_id": "m1"}, {"$set": {"project": "Alpha"}})
    resumed = migration.resume(db, failed["job_id"])
    assert resumed["state"] == "complete"
    assert db.schema_migration_errors.count_documents({"plan_hash": plan["plan_hash"]}) == 0


def test_apply_refuses_unresolved_project_scope_until_mapping_provided() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project=None, tags=[], scope="project")
    plan = migration.dry_run(db)
    with pytest.raises(ValueError, match="unresolved"):
        migration.apply(db, plan["plan_hash"])
    mapped = migration.dry_run(db, mapping={"memory_projects": {"m1": "workspace"}})
    assert migration.apply(db, mapped["plan_hash"], mapping={"memory_projects": {"m1": "workspace"}})["state"] == "complete"


def test_migration_preserves_repair_report_and_r2_etag(store, monkeypatch) -> None:
    memory_store, fake_r2 = store
    monkeypatch.delenv("MEMORY_ORG_DUAL_WRITE", raising=False)
    created = memory_store.store(
        content="repair check body",
        project="Legacy Project",
        tags=["Legacy Tag"],
        memory_id="migration-repair-check",
    )
    key = "memories/migration-repair-check.md"
    etag_before = fake_r2.head(key)["etag"]
    repair_before = memory_store.repair_report()
    plan = migration.dry_run(memory_store._db)

    result = migration.apply(memory_store._db, plan["plan_hash"])

    etag_after = fake_r2.head(key)["etag"]
    repair_after = memory_store.repair_report()
    assert result["state"] == "complete"
    assert created["r2_etag"] == etag_before
    assert etag_after == etag_before
    assert repair_before == repair_after
    assert repair_after["consistent"] is True
    assert "workspace_slug:" not in fake_r2.get_md(key)


def test_apply_dual_writes_principal_workspace_acl() -> None:
    db = mongo_db.get_db()
    _memory(db, "m1", project="Alpha Team", tags=[])
    db.api_tokens.insert_one({"_id": "tok1", "memory_access": "all", "allowed_projects": ["Alpha Team"], "allowed_tags": ["Important Tag"]})
    db.oauth_tokens.insert_one({"_id": "oauth1", "memory_access": "all", "allowed_projects": []})
    plan = migration.dry_run(db)

    result = migration.apply(db, plan["plan_hash"])

    assert result["state"] == "complete"
    assert db.api_tokens.find_one({"_id": "tok1"})["allowed_workspaces"] == ["alpha-team"]
    assert db.api_tokens.find_one({"_id": "tok1"})["allowed_projects"] == ["Alpha Team"]
    assert db.api_tokens.find_one({"_id": "tok1"})["allowed_tag_slugs"] == ["important-tag"]
    assert db.oauth_tokens.find_one({"_id": "oauth1"})["allowed_workspaces"] == []
