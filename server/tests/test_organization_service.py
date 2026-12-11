from __future__ import annotations

from memory_mcp import organization
from memory_mcp.organization_service import OrganizationService, OrganizationServiceError


def _service(store, monkeypatch):
    memory_store, _fake_r2 = store
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    organization.ensure_organization_indexes(memory_store._db, memory_store._cfg.memory_collection)
    return OrganizationService(memory_store)


def test_service_workspace_tag_and_view_contract(store, monkeypatch):
    service = _service(store, monkeypatch)
    audit_events = []
    service.audit = lambda **event: audit_events.append(event)
    tag = service.create_tag("Planning")
    workspace = service.create_workspace("Team Alpha", "Team Alpha", default_tags=["Planning"], pinned_tags=["planning"])
    assert workspace["slug"] == "team-alpha"
    assert workspace["default_tags"] == [tag["slug"]]
    assert service.update_workspace("team-alpha", {"description": "Project team"})["description"] == "Project team"
    service.db.tag_definitions.update_one({"slug": "planning"}, {"$set": {"aliases": ["Old Planning"]}})
    assert service.update_tag("Old Planning", {"label": "Roadmap"})["label"] == "Roadmap"
    view = service.create_view("Private roadmap", filters={"tags": ["Old Planning"], "tag_match": "all"})
    assert view["filters"]["tags"] == ["planning"]
    assert service.update_view(view["id"], name="Updated roadmap")["name"] == "Updated roadmap"
    assert service.delete_view(view["id"])["deleted"] is True
    assert service.set_workspace_archived("team-alpha", True)["status"] == "archived"
    assert service.set_workspace_archived("team-alpha", False)["status"] == "active"
    actions = {event["action"] for event in audit_events}
    assert {"organization.tag_create", "organization.workspace_create", "organization.view_create", "organization.view_delete"}.issubset(actions)


def test_service_workspace_removal_resumes_bounded_batches(store, monkeypatch):
    service = _service(store, monkeypatch)
    audit_events = []
    service.audit = lambda **event: audit_events.append(event)
    service.create_workspace("source", "Source")
    service.create_workspace("target", "Target")
    first = service.store.store(content="first", workspace="source")
    second = service.store.store(content="second", workspace="source")
    view = service.create_view("Shared", visibility="workspace", workspace="source", filters={"workspace": "source"})
    payload = {"action": "reassign", "target": "target", "idempotency_key": "service-reassign", "batch_size": 1}
    dry = service.remove_workspace("source", dry_run=True, **payload)
    assert dry["summary"]["memories"] == 2
    first_batch = service.remove_workspace("source", **payload)
    assert first_batch["has_more"] is True
    last = service.remove_workspace("source", **payload)
    assert last["state"] == "complete"
    assert service.store.get(first["id"], include_content=False)["workspace_slug"] == "target"
    assert service.store.get(second["id"], include_content=False)["workspace_slug"] == "target"
    moved_view = service.db.saved_views.find_one({"id": view["id"]})
    assert moved_view["workspace_slug"] == "target"
    assert moved_view["filters"]["workspace"] == "target"
    assert "organization.workspace_remove" in {event["action"] for event in audit_events}


def test_service_tag_merge_retries_failed_batch(store, monkeypatch):
    service = _service(store, monkeypatch)
    audit_events = []
    service.audit = lambda **event: audit_events.append(event)
    source = service.create_tag("Old tag")
    target = service.create_tag("New tag")
    first = service.store.store(content="first", tags=[source["label"]])
    second = service.store.store(content="second", tags=[source["label"]])
    original_update = service.store.update
    calls = {"n": 0}

    def fail_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("temporary R2 failure")
        return original_update(*args, **kwargs)

    monkeypatch.setattr(service.store, "update", fail_once)
    payload = {"action": "merge", "target_value": target["slug"], "idempotency_key": "service-tag-merge", "batch_size": 1}
    assert service.remove_tag(source["slug"], **payload)["has_more"] is True
    assert service.remove_tag(source["slug"], **payload)["has_more"] is True
    assert service.remove_tag(source["slug"], **payload)["state"] == "complete"
    assert service.store.get(first["id"], include_content=False)["tag_slugs"] == [target["slug"]]
    assert service.store.get(second["id"], include_content=False)["tag_slugs"] == [target["slug"]]
    assert "organization.tag_merge" in {event["action"] for event in audit_events}


def test_service_management_gate_and_permission(store, monkeypatch):
    memory_store, _fake_r2 = store
    service = OrganizationService(memory_store)
    try:
        service.list_workspaces()
    except OrganizationServiceError as exc:
        assert "MEMORY_ORG_API=1" in str(exc)
    else:
        raise AssertionError("management API gate was not enforced")

    monkeypatch.setenv("MEMORY_ORG_API", "1")
    class ReadOnly:
        kind = "token"
        workspace_access = "all"
        def has_scope(self, scope):
            return scope == "memory:read"
    denied = OrganizationService(memory_store, ReadOnly())
    try:
        denied.create_workspace("blocked", "Blocked")
    except OrganizationServiceError as exc:
        assert "workspace:manage" in str(exc)
    else:
        raise AssertionError("workspace manager permission was not enforced")
