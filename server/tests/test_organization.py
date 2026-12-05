"""Organization schema/index bootstrap tests (explicit operator path)."""

from __future__ import annotations

import pytest
from pymongo.errors import DuplicateKeyError

from memory_mcp import mongo_db, organization


def test_explicit_indexes_create_and_verify_idempotently() -> None:
    db = mongo_db.get_db()

    first = organization.ensure_organization_indexes(db, "memories")
    second = organization.ensure_organization_indexes(db, "memories")

    assert "workspace_slug_unique" in first["workspaces"]
    assert "canonical_tag_slugs" in first["memories"]
    assert first == second
    db.workspaces.insert_one({"slug": "product"})
    with pytest.raises(DuplicateKeyError):
        db.workspaces.insert_one({"slug": "product"})


def test_slug_normalization_and_deduplication() -> None:
    assert organization.normalize_slug("  Café / API_v2 ") == "café-api-v2"
    assert organization.workspace_slug("My  Workspace") == "my-workspace"
    assert organization.tag_slugs(["Auth", "AUTH", "backend api"]) == ["auth", "backend-api"]
    with pytest.raises(organization.OrganizationValidationError):
        organization.workspace_slug("__unassigned__")
    with pytest.raises(organization.OrganizationValidationError):
        organization.tag_slugs(["---"])


def test_store_keeps_legacy_defaults_when_dual_write_is_off(store, monkeypatch) -> None:
    store, fake_r2 = store
    monkeypatch.delenv("MEMORY_ORG_DUAL_WRITE", raising=False)
    created = store.store(
        content="legacy behavior",
        tags=["Mixed Case"],
        project="Legacy Name",
        memory_id="dual-write-off",
    )
    assert created["workspace_slug"] is None
    assert created["tag_slugs"] == []
    assert created["organization_schema_version"] == 0
    markdown = fake_r2.get_md("memories/dual-write-off.md")
    assert "project: Legacy Name" in markdown
    assert "tags: [Mixed Case]" in markdown


def test_store_dual_writes_canonical_fields_only_when_enabled(store, monkeypatch) -> None:
    store, fake_r2 = store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    created = store.store(
        content="remember this",
        title="Canonical write",
        tags=["Mixed Case", "mixed_case"],
        project="My Workspace",
        memory_id="dual-write-on",
    )
    assert created["workspace_slug"] == "my-workspace"
    assert created["tag_slugs"] == ["mixed-case"]
    assert created["organization_schema_version"] == organization.ORGANIZATION_SCHEMA_VERSION
    markdown = fake_r2.get_md("memories/dual-write-on.md")
    assert "workspace_slug:" not in markdown
    assert "tag_slugs:" not in markdown
    assert "project: my-workspace" in markdown
    assert "tags: [mixed-case]" in markdown


def test_update_dual_writes_changed_organization_fields(store, monkeypatch) -> None:
    store, _fake_r2 = store
    monkeypatch.delenv("MEMORY_ORG_DUAL_WRITE", raising=False)
    store.store(content="body", project="Old Project", tags=["old"], memory_id="dual-write-update")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "true")
    updated = store.update(
        "dual-write-update", project="New Project", tags=["New Tag"]
    )
    assert updated["workspace_slug"] == "new-project"
    assert updated["tag_slugs"] == ["new-tag"]
    assert updated["organization_schema_version"] == organization.ORGANIZATION_SCHEMA_VERSION
    markdown = store._r2.get_md("memories/dual-write-update.md")
    assert "project: new-project" in markdown
    assert "tags: [new-tag]" in markdown


def test_content_only_update_preserves_legacy_project_and_tags(store, monkeypatch) -> None:
    store, fake_r2 = store
    monkeypatch.delenv("MEMORY_ORG_DUAL_WRITE", raising=False)
    store.store(
        content="body",
        project="Legacy Name",
        tags=["Mixed Case"],
        memory_id="legacy-frontmatter",
    )
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    store.update("legacy-frontmatter", content="updated body")
    markdown = fake_r2.get_md("memories/legacy-frontmatter.md")
    assert "project: Legacy Name" in markdown
    assert "tags: [Mixed Case]" in markdown


def test_legacy_project_reads_remain_authoritative_during_shadow_mode(store, monkeypatch) -> None:
    memory_store, _fake_r2 = store
    monkeypatch.delenv("MEMORY_ORG_DUAL_WRITE", raising=False)
    memory_store.store(
        content="legacy query path",
        project="Legacy Name",
        tags=["Mixed Case"],
        memory_id="shadow-legacy-read",
    )
    memory_store._coll.update_one(
        {"_id": "shadow-legacy-read"},
        {"$set": {"workspace_slug": "canonical-name", "tag_slugs": ["canonical-tag"], "organization_schema_version": 1}},
    )

    assert [item["id"] for item in memory_store.list(project="Legacy Name")] == ["shadow-legacy-read"]
    assert memory_store.list(project="canonical-name") == []


def test_memory_index_doc_has_additive_canonical_fields(cfg) -> None:
    from datetime import datetime, timezone

    from memory_mcp.schema import build_index_doc, render_markdown

    now = datetime.now(timezone.utc)
    doc = build_index_doc(
        memory_id="organization-schema-test",
        content="body",
        title="title",
        type_="note",
        tags=["Mixed Case"],
        scope="global",
        project="Legacy Project",
        agent=None,
        source="test",
        metadata={},
        r2_etag="etag",
        bytes_=4,
        created_at=now,
        updated_at=now,
        expires_at=None,
    )

    assert doc["workspace_slug"] is None
    assert doc["tag_slugs"] == []
    assert doc["organization_schema_version"] == 0
    markdown = render_markdown(doc, "body")
    assert "workspace_slug:" not in markdown
    assert "tag_slugs:" not in markdown
    assert "organization_schema_version:" not in markdown
