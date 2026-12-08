from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from memory_mcp import server as server_mod
from memory_mcp import access, organization
from memory_mcp.web import app as app_mod
from memory_mcp.web.api_tokens import TokenStore


@pytest.fixture
def mcp_auth(store, tmp_path, monkeypatch):
    memory_store, _fake_r2 = store
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    memory_store._cfg.save()
    monkeypatch.setattr(app_mod, "_store", lambda: memory_store)
    monkeypatch.setattr(server_mod, "_store_obj", lambda: memory_store)
    import mongomock
    from memory_mcp.web.audit import AuditStore

    audit = AuditStore(memory_store._cfg, mongo_client=mongomock.MongoClient())
    monkeypatch.setattr(app_mod, "_audit", lambda: audit)
    with TestClient(app_mod.app) as client:
        yield client, memory_store


def _token(**kwargs) -> tuple[object, dict[str, str]]:
    kwargs.setdefault("scopes", ["memory:read", "memory:write", "memory:delete"])
    kwargs.setdefault("memory_access", "own")
    rec, plaintext = TokenStore().create(name=kwargs.pop("name", "agent-a"), **kwargs)
    return rec, {"Authorization": f"Bearer {plaintext}"}


def _call(client: TestClient, headers: dict[str, str], name: str, arguments: dict) -> dict:
    response = client.post(
        "/api/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _payload(result: dict) -> dict:
    assert result["result"].get("isError") is not True, result
    text = result["result"]["content"][0]["text"]
    return json.loads(text)


def test_foreign_memory_get_is_hidden(mcp_auth) -> None:
    client, store = mcp_auth
    rec, headers = _token()
    mine = store.store(content="my memo", owner=rec.id)
    foreign = store.store(content="foreign-secret", owner="tok_other")

    own = _call(client, headers, "memory_get", {"memory_id": mine["id"]})
    assert _payload(own)["content"].strip() == "my memo"

    response = client.post(
        "/api/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_get", "arguments": {"memory_id": foreign["id"]}},
        },
    )
    assert response.status_code == 200
    assert "foreign-secret" not in response.text
    assert response.json()["result"]["isError"] is True


def test_list_search_and_stats_are_owner_scoped(mcp_auth) -> None:
    client, store = mcp_auth
    rec, headers = _token()
    store.store(content="shared secret", owner=rec.id)
    store.store(content="shared secret", owner="tok_other")

    rows = _payload(_call(client, headers, "memory_list", {"limit": 50}))
    assert len(rows) == 1
    assert rows[0]["owner"] == rec.id

    found = _payload(
        _call(client, headers, "memory_search", {"query": "shared", "mode": "keyword"})
    )
    assert len(found) == 1
    assert found[0]["owner"] == rec.id

    stats = _payload(_call(client, headers, "memory_stats", {}))
    assert stats["total"] == 1


def test_store_assigns_owner_and_write_allowlists(mcp_auth) -> None:
    client, store = mcp_auth
    rec, headers = _token(allowed_projects=["alpha"], allowed_tags=["work"])

    created = _payload(
        _call(
            client,
            headers,
            "memory_store",
            {
                "content": "allowed",
                "project": "alpha",
                "tags": ["work"],
            },
        )
    )
    assert created["owner"] == rec.id
    workspace_matches = _payload(_call(client, headers, "memory_search", {
        "query": "allowed", "workspace": "alpha", "tags": ["work"], "tag_match": "all",
    }))
    assert [row["id"] for row in workspace_matches] == [created["id"]]
    workspace_list = _payload(_call(client, headers, "memory_list", {
        "workspace": "alpha", "tags": ["work"], "tag_match": "all",
    }))
    assert [row["id"] for row in workspace_list] == [created["id"]]

    all_rec, all_headers = _token(name="all-owner", memory_access="all")
    all_created = _payload(
        _call(client, all_headers, "memory_store", {"content": "all access write"})
    )
    assert all_created["owner"] == all_rec.id

    denied = _call(
        client,
        headers,
        "memory_store",
        {"content": "denied", "project": "beta", "tags": ["work"]},
    )
    assert denied["result"]["isError"] is True
    assert store.count() == 2


def test_foreign_update_delete_archive_are_blocked(mcp_auth) -> None:
    client, store = mcp_auth
    _rec, headers = _token()
    foreign = store.store(content="foreign body", owner="tok_other")

    for name, args in (
        ("memory_update", {"memory_id": foreign["id"], "content": "hijacked"}),
        ("memory_delete", {"memory_id": foreign["id"]}),
        ("memory_archive", {"memory_id": foreign["id"]}),
        ("memory_unarchive", {"memory_id": foreign["id"]}),
    ):
        result = _call(client, headers, name, args)
        assert result["result"]["isError"] is True, (name, result)

    assert store.get(foreign["id"])["content"].strip() == "foreign body"
    assert store.get(foreign["id"])["archived_at"] is None


def test_remote_store_tools_require_identity(mcp_auth) -> None:
    client, _store = mcp_auth
    assert server_mod._require_identity() is None

    identity_token = server_mod._request_identity.set(None)
    remote_token = server_mod._remote_request.set(True)
    try:
        with pytest.raises(PermissionError):
            server_mod._require_identity()
    finally:
        server_mod._remote_request.reset(remote_token)
        server_mod._request_identity.reset(identity_token)


def test_organization_mcp_tools_require_management_scopes_without_implying_write(mcp_auth, monkeypatch) -> None:
    client, store = mcp_auth
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    organization.ensure_organization_indexes(store._db, store._cfg.memory_collection)

    _reader, reader_headers = _token()
    listed = client.post(
        "/api/mcp/", headers=reader_headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
    assert {"memory_workspace_create", "memory_tag_create", "memory_view_create"}.issubset(tools)
    assert "workspace:manage" in tools["memory_workspace_create"]["description"]
    assert "tag:manage" in tools["memory_tag_create"]["description"]
    assert "__unassigned__" in tools["memory_search"]["description"]
    assert "tag_match" in tools["memory_list"]["description"]
    denied = client.post(
        "/api/mcp/", headers=reader_headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "memory_workspace_create", "arguments": {"slug": "blocked", "name": "Blocked"}}},
    )
    assert denied.status_code == 403
    assert "workspace:manage" in denied.json()["error"]
    tag_denied = client.post(
        "/api/mcp/", headers=reader_headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "memory_tag_create", "arguments": {"label": "Blocked"}}},
    )
    assert tag_denied.status_code == 403
    assert "tag:manage" in tag_denied.json()["error"]
    private_view = _payload(_call(client, reader_headers, "memory_view_create", {"name": "Private"}))
    assert private_view["visibility"] == "private"

    workspace_token, workspace_headers = _token(
        name="workspace-manager", scopes=["memory:read", "workspace:manage"],
        memory_access="all", workspace_access="all",
    )
    assert "memory:write" not in workspace_token.scopes
    created = _call(client, workspace_headers, "memory_workspace_create", {"slug": "alpha", "name": "Alpha"})
    assert _payload(created)["slug"] == "alpha"
    shared_denied = _call(client, reader_headers, "memory_view_create", {
        "name": "Shared", "visibility": "workspace", "workspace": "alpha",
    })
    assert shared_denied["result"]["isError"] is True
    assert "workspace:manage" in shared_denied["result"]["content"][0]["text"]

    tag_token, tag_headers = _token(
        name="tag-manager", scopes=["memory:read", "tag:manage"],
        memory_access="all", workspace_access="all",
    )
    assert "memory:write" not in tag_token.scopes
    created_tag = _call(client, tag_headers, "memory_tag_create", {"label": "Planning"})
    assert _payload(created_tag)["slug"] == "planning"


def test_link_and_related_do_not_cross_owner(mcp_auth) -> None:
    client, store = mcp_auth
    rec, headers = _token()
    mine = store.store(content="mine", owner=rec.id)
    other = store.store(content="foreign linked", owner="tok_other")
    store.link(mine["id"], other["id"])

    related = client.get(f"/api/memories/{mine['id']}/related", headers=headers)
    assert related.status_code == 200
    assert related.json()["related"] == []

    linked = client.post(
        f"/api/memories/{mine['id']}/link",
        headers=headers,
        json={"related_id": other["id"]},
    )
    assert linked.status_code == 403


def test_related_applies_owner_and_constraint_at_store_level(mcp_auth) -> None:
    _client, store = mcp_auth
    mine = store.store(content="mine", owner="tok_alice", project="alpha")
    visible = store.store(content="visible", owner="tok_alice", project="alpha")
    hidden = store.store(content="hidden", owner="tok_bob", project="beta")
    store.link(mine["id"], visible["id"])
    store.link(mine["id"], hidden["id"])

    rows = store.related(
        mine["id"],
        owner="tok_alice",
        constraint=access.memory_constraint(
            type(
                "I",
                (),
                {
                    "kind": "token",
                    "allowed_projects": ["alpha"],
                    "allowed_tags": [],
                    "allowed_memory_scopes": [],
                },
            )()
        ),
    )
    assert [row["id"] for row in rows] == [visible["id"]]


def test_all_access_token_sees_foreign_subject_to_allowlists(mcp_auth) -> None:
    client, store = mcp_auth
    foreign = store.store(content="foreign all-access", owner="tok_other", project="alpha")
    blocked = store.store(content="foreign blocked", owner="tok_other", project="beta")

    _rec, headers = _token(memory_access="all")
    assert _payload(
        _call(client, headers, "memory_get", {"memory_id": foreign["id"]})
    )["id"] == foreign["id"]
    assert len(_payload(_call(client, headers, "memory_list", {"limit": 50}))) == 2

    _scoped, scoped_headers = _token(
        name="scoped", memory_access="all", allowed_projects=["alpha"]
    )
    rows = _payload(_call(client, scoped_headers, "memory_list", {"limit": 50}))
    assert [row["id"] for row in rows] == [foreign["id"]]
    denied = _call(client, scoped_headers, "memory_get", {"memory_id": blocked["id"]})
    assert denied["result"]["isError"] is True


def test_local_stdio_tools_remain_unrestricted(mcp_auth) -> None:
    _client, store = mcp_auth
    foreign = store.store(content="local operator", owner="tok_other")
    assert server_mod.remote_identity() is False
    _store, doc, identity = server_mod._visible_memory(foreign["id"])
    assert doc["id"] == foreign["id"]
    assert identity is None


def test_scope_acl_denies_foreign_user_scope_memory_get(mcp_auth) -> None:
    """With scope_acl on, MCP memory_get cannot read another owner's user-scope memory."""
    client, store = mcp_auth
    rec, headers = _token(name="acl-mcp", memory_access="all", scope_acl=True)
    mine = store.store(content="acl mine", scope="user", owner=rec.id)
    theirs = store.store(content="acl secret", scope="user", owner="tok_human")

    own = _call(client, headers, "memory_get", {"memory_id": mine["id"]})
    assert _payload(own)["content"].strip() == "acl mine"

    response = client.post(
        "/api/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_get", "arguments": {"memory_id": theirs["id"]}},
        },
    )
    assert response.status_code == 200
    assert "acl secret" not in response.text
    assert response.json()["result"]["isError"] is True
