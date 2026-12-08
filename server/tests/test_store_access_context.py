from __future__ import annotations

import pytest

from memory_mcp.access import AccessDenied, MemoryAccessContext
from memory_mcp.web.api_tokens import AuthIdentity


def _seed_tags(store, *tags: str) -> None:
    for tag in tags:
        slug = tag.casefold().replace(" ", "-")
        store._db.tag_definitions.insert_one({"slug": slug, "name": tag, "status": "active"})


def _context() -> MemoryAccessContext:
    return MemoryAccessContext(
        AuthIdentity(
            kind="token",
            name="limited",
            scopes=["memory:read", "memory:write", "memory:delete"],
            token_id="tok_limited",
            memory_access="all",
            workspace_access="selected",
            allowed_workspaces=["alpha"],
            allowed_tags=["blue"],
            allowed_tag_slugs=["blue"],
        )
    )


def test_store_read_and_write_entrypoints_enforce_canonical_access(store, monkeypatch):
    s, _ = store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    _seed_tags(s, "blue")
    allowed = s.store(
        content="alpha body", project="alpha", tags=["blue"], owner="tok_limited"
    )
    hidden = s.store(
        content="beta body", project="beta", tags=["blue"], owner="tok_limited"
    )
    access = _context()

    assert [row["id"] for row in s.list(access=access)] == [allowed["id"]]
    assert [row["id"] for row in s.search("alpha", access=access)] == [allowed["id"]]
    assert s.count(access=access) == 1
    assert s.stats(access=access)["active"] == 1
    assert [row["tag"] for row in s.list_tags(access=access)] == ["blue"]
    assert {node["id"] for node in s.graph(access=access)["nodes"]} == {allowed["id"]}
    assert s.duplicates(access=access) == []
    assert s.related(allowed["id"], access=access) == []
    assert s.get(allowed["id"], access=access)["id"] == allowed["id"]
    assert s.download(allowed["id"], access=access)["id"] == allowed["id"]

    with pytest.raises(AccessDenied):
        s.list(project="beta", access=access)
    with pytest.raises(AccessDenied):
        s.get(hidden["id"], access=access)
    with pytest.raises(AccessDenied):
        s.download(hidden["id"], access=access)
    with pytest.raises(AccessDenied):
        s.store(content="denied", project="beta", tags=["blue"], access=access)
    with pytest.raises(AccessDenied):
        s.update(allowed["id"], project="beta", access=access)
    with pytest.raises(AccessDenied):
        s.archive(hidden["id"], access=access)
    with pytest.raises(AccessDenied):
        s.unarchive(hidden["id"], access=access)
    with pytest.raises(AccessDenied):
        s.delete(hidden["id"], access=access)
    with pytest.raises(AccessDenied):
        s.link(allowed["id"], hidden["id"], access=access)


def test_store_bulk_tags_history_and_purge_are_context_scoped(store, monkeypatch):
    s, _ = store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    _seed_tags(s, "blue")
    alpha = s.store(
        content="alpha original", project="alpha", tags=["blue"], owner="tok_limited"
    )
    beta = s.store(
        content="beta original", project="beta", tags=["blue"], owner="tok_limited"
    )
    access = _context()

    result = s.bulk_edit(
        [alpha["id"], beta["id"]], add_tags=["blue"], access=access
    )
    assert result["updated"] == [alpha["id"]]
    assert result["errors"][0]["id"] == beta["id"]
    assert result["errors"][0]["error"].startswith("Forbidden:")

    s.update(alpha["id"], content="alpha changed", access=access)
    history = s.history(alpha["id"], access=access)
    assert history
    version = history[0]["version"]
    assert s.get_version(alpha["id"], version, access=access)["memory_id"] == alpha["id"]
    assert s.restore(alpha["id"], version, access=access)["id"] == alpha["id"]
    with pytest.raises(AccessDenied):
        s.history(beta["id"], access=access)
    with pytest.raises(AccessDenied):
        s.get_version(beta["id"], 1, access=access)

    assert s.archive(alpha["id"], access=access)["archived_at"] is not None
    s.archive(beta["id"])
    assert s.purge_archived(access=access) == 1
    assert s.get(beta["id"])["id"] == beta["id"]


def test_tag_mutations_are_scoped_and_cannot_assign_blocked_tags(store, monkeypatch):
    s, _ = store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    _seed_tags(s, "blue", "green")
    alpha = s.store(content="alpha", project="alpha", tags=["blue"])
    beta = s.store(content="beta", project="beta", tags=["blue"])
    access = _context()

    with pytest.raises(AccessDenied):
        s.rename_tag("blue", "green", access=access)
    assert s.get(alpha["id"])["tags"] == ["blue"]

    assert s.delete_tag("blue", access=access) == 1
    assert s.get(alpha["id"])["tags"] == []
    assert s.get(beta["id"])["tags"] == ["blue"]


def test_selected_workspace_unassigned_and_ownership_matrix(store, monkeypatch):
    s, _ = store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    alpha = s.store(content="alpha owner", project="alpha", owner="tok_owner")
    same_workspace_other_owner = s.store(
        content="alpha other", project="alpha", owner="tok_other"
    )
    unassigned = s.store(content="unassigned", owner="tok_owner")

    own_selected = MemoryAccessContext(
        AuthIdentity(
            kind="token", name="owner", scopes=["memory:read"],
            token_id="tok_owner", memory_access="own",
            workspace_access="selected", allowed_workspaces=["alpha"],
        )
    )
    assert [row["id"] for row in s.list(access=own_selected)] == [alpha["id"]]
    with pytest.raises(AccessDenied):
        s.get(same_workspace_other_owner["id"], access=own_selected)
    with pytest.raises(AccessDenied):
        s.get(unassigned["id"], access=own_selected)

    unassigned_grant = MemoryAccessContext(
        AuthIdentity(
            kind="token", name="unassigned-reader", scopes=["memory:read"],
            memory_access="all", workspace_access="selected",
            allowed_workspaces=["__unassigned__"],
        )
    )
    assert s.get(unassigned["id"], access=unassigned_grant)["id"] == unassigned["id"]
    with pytest.raises(AccessDenied):
        s.get(alpha["id"], access=unassigned_grant)

    all_in_alpha = MemoryAccessContext(
        AuthIdentity(
            kind="token", name="all-alpha", scopes=["memory:read"],
            memory_access="all", workspace_access="selected",
            allowed_workspaces=["alpha"],
        )
    )
    assert {row["id"] for row in s.list(access=all_in_alpha)} == {
        alpha["id"], same_workspace_other_owner["id"]
    }


def test_access_context_enforces_scopes_at_store_boundary(store):
    s, _ = store
    read_only = MemoryAccessContext(
        AuthIdentity(kind="token", name="reader", scopes=["memory:read"], memory_access="all")
    )
    with pytest.raises(AccessDenied, match="memory:write"):
        s.store(content="cannot write", access=read_only)
    existing = s.store(content="read only", owner="reader")
    assert s.get(existing["id"], access=read_only)["id"] == existing["id"]
    with pytest.raises(AccessDenied, match="memory:write"):
        s.update(existing["id"], content="denied", access=read_only)
    with pytest.raises(AccessDenied, match="memory:delete"):
        s.delete(existing["id"], access=read_only)
