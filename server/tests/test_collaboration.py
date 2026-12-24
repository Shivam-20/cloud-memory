"""Protected records are opt-in and invisible to legacy retrieval."""
import pytest

from memory_mcp.access import AccessDenied, MemoryAccessContext
from memory_mcp.collaboration import Collaboration, Conflict
from memory_mcp.web.api_tokens import AuthIdentity


def user(name, **extra):
    identity = AuthIdentity("user", name, ["memory:read", "memory:write", "memory:delete",
                                           "workspace:manage"], memory_access="all", **extra)
    identity.principal_id = name
    return identity


@pytest.fixture
def team(store, monkeypatch):
    monkeypatch.setenv("MEMORY_COLLABORATION", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    db = store[0]._db
    db.tag_definitions.insert_one({"slug": "ok", "status": "active"})
    db.workspaces.insert_one({"slug": "alpha", "status": "active"})
    people = {name: user(name) for name in ("alice", "bob", "eve")}
    api = Collaboration(db, "alpha", people.get)
    api.membership(MemoryAccessContext(AuthIdentity("admin", "root", [], principal_id="bootstrap:root")), "bootstrap", "alice")
    return api, people


def enroll(api, people, role="editor", name="bob"):
    api.membership(MemoryAccessContext(people["alice"]), "invite", name, role)
    actor = MemoryAccessContext(people[name])
    api.membership(actor, "accept", name)
    return actor


def test_private_isolation_and_share(team, store):
    api, people = team
    bob = enroll(api, people)
    alice = MemoryAccessContext(people["alice"])
    doc = api.execute(bob, "create", content="SECRET")
    key = doc["id"]
    assert not store[0]._coll.count_documents({})
    assert not store[1].objects
    assert api.execute(alice, "search", query="SECRET") == []
    for op in ("read", "export", "delete", "preview-share"):
        with pytest.raises(AccessDenied):
            api.execute(alice, op, id=key, version=1)
    with pytest.raises(AccessDenied):
        api.simulate(alice, "bob", "read", id=key)
    with pytest.raises(Conflict):
        api.execute(bob, "share", id=key, version=1)
    preview = api.execute(bob, "preview-share", id=key, version=1)
    api.execute(bob, "update", id=key, version=1, content="revised")
    with pytest.raises(Conflict):
        api.execute(bob, "share", id=key, version=2, preview=preview["preview"])
    preview = api.execute(bob, "preview-share", id=key, version=2)
    api.execute(bob, "share", id=key, version=2, preview=preview["preview"])
    assert api.execute(alice, "export", id=key)["content"] == "revised"
    assert api.execute(alice, "search", query="rev")[0]["id"] == key


@pytest.mark.parametrize("role", ["viewer", "editor", "manager"])
@pytest.mark.parametrize("op", ["read", "search", "export", "create", "update", "archive", "delete"])
def test_policy_parity(team, role, op):
    api, people = team
    bob = enroll(api, people, role)
    alice = MemoryAccessContext(people["alice"])
    doc = api.execute(alice, "create", content="sample", visibility="shared")
    args = {"id": doc["id"], "version": 1, "content": "changed"}
    if op == "create":
        args = {"content": "new"}
    decision = api.simulate(alice, "bob", op, **args)
    expected = role != "viewer" or op in {"read", "search", "export"}
    assert decision["allowed"] == expected
    if expected:
        assert api.execute(bob, op, **args)
    else:
        with pytest.raises(AccessDenied):
            api.execute(bob, op, **args)


def test_revocation_and_recreation(team):
    api, people = team
    alice = MemoryAccessContext(people["alice"])
    with pytest.raises(Conflict):
        api.membership(alice, "remove", "alice")
    api.membership(alice, "invite", "bob", "editor")
    with pytest.raises(AccessDenied):
        api.membership(MemoryAccessContext(people["eve"]), "accept", "bob")
    bob = MemoryAccessContext(people["bob"])
    api.membership(bob, "accept", "bob")
    doc = api.execute(bob, "create", content="only me")
    old = people.pop("bob")
    with pytest.raises(AccessDenied):
        api.execute(bob, "read", id=doc["id"])
    people["bob"] = old
    api.membership(alice, "remove", "bob")
    with pytest.raises(AccessDenied):
        api.execute(bob, "read", id=doc["id"])
    people["new"] = user("new")
    people["new"].name = "bob"
    new = enroll(api, people, name="new")
    with pytest.raises(AccessDenied):
        api.execute(new, "read", id=doc["id"])


def test_principal_recreation():
    from memory_mcp.web.users import UserStore, user_principal
    store = UserStore()
    one = store.create_with_hash(username="person", password_hash="ignored")
    assert user_principal("person") == one.principal_id
    store.update("person", disabled=True)
    assert user_principal("person") is None
    store.delete("person")
    two = store.create_with_hash(username="person", password_hash="ignored")
    assert two.principal_id != one.principal_id


@pytest.mark.parametrize("limits,allowed", [
    ({"memory_access": "own"}, False),
    ({"allowed_tag_slugs": ["other"]}, False),
    ({"allowed_memory_scopes": ["user"]}, False),
    ({"allowed_tag_slugs": ["ok"]}, True),
    ({}, True),
])
def test_token_policy_and_rotation(team, limits, allowed):
    api, people = team
    alice = MemoryAccessContext(people["alice"])
    options = {"memory_access": "all", **limits}
    people["token:one"] = AuthIdentity("token", "alice", ["memory:read", "memory:write"],
                                       token_id="one", **options)
    token = enroll(api, people, name="token:one")
    personal = api.execute(alice, "create", content="private", tags=["ok"])
    with pytest.raises(AccessDenied):
        api.execute(token, "read", id=personal["id"])
    with pytest.raises(AccessDenied):
        api.execute(token, "create", content="private", tags=["ok"])
    shared = api.execute(alice, "create", content="shared", tags=["ok"], visibility="shared")
    decision = api.simulate(alice, "token:one", "read", id=shared["id"])
    assert decision["allowed"] == allowed
    assert bool(api.execute(token, "search")) == allowed
    people.pop("token:one")
    with pytest.raises(AccessDenied):
        api.execute(token, "read", id=shared["id"])
    people["token:two"] = AuthIdentity("token", "alice", ["memory:read"], token_id="two",
                                       memory_access="all")
    with pytest.raises(AccessDenied):
        api.execute(MemoryAccessContext(people["token:two"]), "read", id=shared["id"])


def test_archived_and_removed_simulation(team):
    api, people = team
    alice = MemoryAccessContext(people["alice"])
    bob = enroll(api, people)
    key = api.execute(alice, "create", content="take", visibility="shared")["id"]
    api.execute(alice, "archive", version=1, id=key)
    assert not api.execute(bob, "search")
    assert api.simulate(alice, "bob", "search", id=key)["rule"] == "archived"
    api.membership(alice, "remove", "bob")
    decision = api.simulate(alice, "bob", "read", id=key)
    assert decision["rule"] == "membership" and decision["change"] == "denied"
    with pytest.raises(AccessDenied):
        api.execute(bob, "read", id=key)


def test_http(store, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from memory_mcp.web.collaboration import register, resolve
    from memory_mcp.web.users import UserStore
    from memory_mcp.web.api_tokens import TokenStore

    account = UserStore().create_with_hash(username="person", password_hash="ignored",
                                            role="editor", permissions=["workspace:manage"],
                                            workspace_access="all")
    token, _ = TokenStore().create(name="reader", scopes=["memory:read"],
                                   workspace_access="all", memory_access="all")
    slug = "abc"
    store[0]._db.workspaces.insert_one({"slug": slug, "status": "active"})
    app = FastAPI()
    actor = None
    register(app, lambda: store[0], lambda request: actor)
    client = TestClient(app)

    def call(action, **args):
        return client.post(f"/api/collaboration/{slug}/{action}", json=args)

    monkeypatch.delenv("MEMORY_COLLABORATION", raising=False)
    assert call("search").status_code == 404
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    monkeypatch.setenv("MEMORY_COLLABORATION", "1")
    assert call("search").status_code == 403
    actor = MemoryAccessContext(AuthIdentity("admin", "root", [], principal_id="bootstrap:root"))
    assert call("bootstrap", principal=account.principal_id).is_success
    actor = MemoryAccessContext(resolve(account.principal_id))
    target = f"token:{token.id}"
    assert call("invite", principal=target, role="viewer").is_success
    key = call("create", content="private").json()["result"]["id"]
    assert call("simulate", principal=target, operation="read", id=key).json()["result"]["rule"] == "membership"
    actor = MemoryAccessContext(resolve(target))
    assert call("accept", principal=target).is_success
    assert call("read", id=key).status_code == 403
    assert call("search").json()["result"] == []
    TokenStore().revoke(token.id)
    assert call("search").status_code == 403


def test_live_routes_reject_stale_cookie_and_legacy_retrieval(store, monkeypatch):
    from fastapi.testclient import TestClient
    from memory_mcp.web import app as web
    from memory_mcp.web.api_tokens import TokenStore
    from memory_mcp.web.users import UserStore

    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "root")
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    monkeypatch.setenv("MEMORY_COLLABORATION", "1")
    monkeypatch.setattr(web, "_store", lambda: store[0])
    store[0]._db.workspaces.insert_one({"slug": "team", "status": "active"})
    users = UserStore()
    fields = dict(username="manager", role="editor", password="manager-password",
                  permissions=["workspace:manage"], workspace_access="all")
    manager = users.create(**fields)
    admin = TestClient(web.app)
    assert admin.post("/api/login", json={"username": "root", "password": "test-admin-pw"}).json()["ok"]
    base = "/api/collaboration/team/"
    assert admin.post(base + "bootstrap", json={"principal": manager.principal_id}).is_success
    client = TestClient(web.app)
    login = {"username": "manager", "password": "manager-password"}
    assert client.post("/api/login", json=login).json()["ok"]
    secret = "restricted-8b121"
    response = client.post(base + "create", json={"content": secret})
    assert response.json()["ok"] and "no-store" in response.headers["cache-control"]
    key = response.json()["result"]["id"]
    token, raw = TokenStore().create(name="manager", scopes=["memory:read"],
                                     workspace_access="all", memory_access="all")
    principal = f"token:{token.id}"
    assert client.post(base + "invite", json={"principal": principal, "role": "viewer"}).is_success
    reader = TestClient(web.app, headers={"Authorization": f"Bearer {raw}"})
    assert reader.post(base + "accept", json={"principal": principal}).is_success
    assert reader.post(base + "read", json={"id": key}).status_code == 403
    assert reader.post(base + "invite", json={"principal": principal}).status_code == 403
    for path in ["/api/memories", "/api/graph", "/api/memories/duplicates",
                 *[f"/api/memories/{key}{suffix}" for suffix in ("", "/related", "/history", "/download")]]:
        result = reader.get(path)
        assert result.status_code < 500 and secret not in result.text
    users.update("manager", disabled=True)
    assert client.post(base + "read", json={"id": key}).status_code == 401
    users.delete("manager")
    users.create(**fields)
    assert client.post(base + "read", json={"id": key}).status_code == 401
    assert client.post("/api/login", json=login).json()["ok"]
    assert client.post(base + "read", json={"id": key}).status_code == 403


def test_dry_run_never_reassigns_legacy_records(team, store):
    api, people = team
    api.legacy_store = store[0]
    alice = MemoryAccessContext(people["alice"])
    original = {"_id": "old", "scope": "project", "workspace_slug": "alpha", "owner": None}
    store[0]._coll.insert_one(original.copy())
    result = api.simulate(alice, "bob", "read", legacy_id="old")
    assert result["change"] == "denied" and result["legacy_allowed"]
    enroll(api, people)
    assert api.simulate(alice, "bob", "read", legacy_id="old")["allowed"]
    assert store[0]._coll.find_one() == original
    assert not api.records.count_documents({})
    with pytest.raises(AccessDenied):
        api.simulate(alice, "bob", "read", legacy_id="missing")


def test_preview_invalidated_by_membership_change(team):
    api, people = team
    alice = MemoryAccessContext(people["alice"])
    key = api.execute(alice, "create", content="secret")["id"]
    preview = api.execute(alice, "preview-share", id=key, version=1)
    bob = enroll(api, people)
    with pytest.raises(Conflict):
        api.execute(alice, "share", id=key, version=1, preview=preview["preview"])
    assert api.execute(bob, "search") == []
    with pytest.raises(AccessDenied):
        api.simulate(bob, "alice", "read", id=key)


def test_access_rechecks_narrowed_token_rights(team):
    api, people = team
    alice = MemoryAccessContext(people["alice"])
    key = api.execute(alice, "create", content="shared", visibility="shared")["id"]
    people["token:t"] = AuthIdentity("token", "reader", ["memory:read"], token_id="t",
                                      memory_access="all")
    stale = enroll(api, people, "viewer", "token:t")
    people["token:t"] = AuthIdentity("token", "reader", ["memory:read"], token_id="t",
                                      memory_access="own")
    with pytest.raises(AccessDenied):
        api.execute(stale, "read", id=key)


def test_revoked_during_read_returns_no_body(team, monkeypatch):
    api, people = team
    bob = enroll(api, people)
    key = api.execute(bob, "create", content="secret")["id"]
    view = api._view

    def revoke(row):
        people.pop("bob")
        return view(row)

    monkeypatch.setattr(api, "_view", revoke)
    with pytest.raises(AccessDenied):
        api.execute(bob, "read", id=key)


def test_membership_and_write_are_serialized(team, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    api, people = team
    other = Collaboration(api.db, "alpha", people.get)
    alice = MemoryAccessContext(people["alice"])
    bob = enroll(api, people)
    key = api.execute(bob, "create", content="before")["id"]
    paused = threading.Event()
    resume = threading.Event()
    update = api.records.update_one

    def hold(*args, **kwargs):
        paused.set()
        assert resume.wait(3)
        return update(*args, **kwargs)

    monkeypatch.setattr(api.records, "update_one", hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        write = pool.submit(api.execute, bob, "update", id=key, content="after", version=1)
        assert paused.wait(3)
        removal = pool.submit(other.membership, alice, "remove", "bob")
        try:
            with pytest.raises(TimeoutError):
                removal.result(timeout=.1)
        finally:
            resume.set()
        assert write.result()["version"] == 2
        removal.result()
    with pytest.raises(AccessDenied):
        api.execute(bob, "update", id=key, content="too late", version=2)


def test_replica_set_transaction_and_revocation(monkeypatch):
    """Opt in only against a disposable loopback replica set, never application config."""
    import os
    from uuid import uuid4
    from pymongo import MongoClient

    port = os.environ.get("MEMORY_TEST_REPLICA_PORT")
    if not port:
        pytest.skip("set MEMORY_TEST_REPLICA_PORT for disposable localhost MongoDB")
    monkeypatch.setenv("MEMORY_COLLABORATION", "1")
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    with MongoClient("127.0.0.1", int(port), directConnection=True,
                     serverSelectionTimeoutMS=3000) as client:
        hello = client.admin.command("hello")
        assert hello.get("setName") and hello.get("isWritablePrimary")
        db = client["memory_transaction_test_" + uuid4().hex]
        people = {name: user(name) for name in ("alice", "bob")}
        try:
            db.users.insert_many([{"principal_id": name} for name in people])
            db.workspaces.insert_one({"slug": "alpha", "status": "active"})
            api = Collaboration(db, "alpha", people.get)
            root = AuthIdentity("admin", "root", [], principal_id="bootstrap:root")
            api.membership(MemoryAccessContext(root), "bootstrap", "alice")

            # Force a failure after insert_one. No body or lock can survive abort.
            def abort(row):
                raise RuntimeError("abort after insert")

            with monkeypatch.context() as patch:
                patch.setattr(api, "_view", abort)
                with pytest.raises(RuntimeError, match="abort after insert"):
                    api.execute(MemoryAccessContext(people["alice"]), "create", content="abort")
            assert api.records.count_documents({}) == 0
            test_membership_and_write_are_serialized((api, people), monkeypatch)
            assert api.records.find_one()["content"] == "after"
            for coll in (db.workspaces, db.users):
                assert not coll.count_documents({"_collaboration_fence": {"$exists": True}})
        finally:
            client.drop_database(db.name)
