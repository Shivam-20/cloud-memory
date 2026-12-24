from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from memory_mcp.access import MemoryAccessContext
from memory_mcp.capture import screen, redact
from memory_mcp.web.capture import register

BASE = "/api/capture/drafts"
NOTE = {"request_id": "first", "title": "Deploy", "content": "Use blue", "workspace": "demo"}
REV = {"revision": 1}


@pytest.fixture
def client(store):
    app = FastAPI()
    identity = SimpleNamespace(kind="token", token_id="alice", memory_access="own",
                               scopes=["memory:read", "memory:write"])
    register(app, lambda: store[0], lambda req: MemoryAccessContext(identity))
    with TestClient(app) as client:
        client.identity = identity
        yield client


@pytest.mark.parametrize("secret", ["api_key =\n 'abc12345678'", "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
                                    "ghp_" + "y" * 32, "Bearer " + "z"*30, "sk-proj-" + "s"*30])
def test_block(client, store, caplog, secret):
    with pytest.raises(ValueError):
        screen(secret)
    screen(redact(secret))
    result = client.post(BASE, json={**NOTE, "content": secret})
    assert result.status_code == 422
    assert secret not in result.text + caplog.text
    assert not store[0]._db.capture_drafts.count_documents({})
    assert not store[1].objects


def test_draft(client, store):
    screen("sha256 " + "abc01234"*8 + "\npassword = os.getenv('APP_PASSWORD')")
    draft = client.post(BASE, json=NOTE).json()
    assert client.post(BASE, json=NOTE).json() == draft
    assert not store[1].objects
    url = BASE + "/" + draft["id"]
    client.identity.token_id = "bob"
    assert not client.get(BASE).json()["drafts"]
    assert client.post(url + "/approve", json=REV).status_code == 404
    client.identity.token_id = "alice"
    assert client.patch(url, json={**REV, "content": "password=topsecret"}).status_code == 422
    assert client.patch(url, json={**REV, "content": "Use green"}).status_code == 200
    assert client.post(url + "/approve", json=REV).status_code == 409
    client.identity.scopes.remove("memory:write")
    assert client.post(url + "/approve", json={"revision": 2}).status_code == 403
    client.identity.scopes.append("memory:write")
    for _ in range(2):
        assert client.post(url + "/approve", json={"revision": 2}).status_code == 200
    assert len(store[1].objects) == 1
    assert "content" not in store[0]._db.capture_drafts.find_one({})


def test_timeout(client, store, monkeypatch):
    url = BASE + "/" + client.post(BASE, json=NOTE).json()["id"]
    original = store[0].store

    def timeout(**kwargs):
        original(**kwargs)
        raise TimeoutError

    monkeypatch.setattr(store[0], "store", timeout)
    assert client.post(url + "/approve", json=REV).status_code == 503
    assert client.post(url + "/approve", json=REV).status_code == 200
    assert len(store[1].objects) == 1


def test_expiry(client, store):
    url = BASE + "/" + client.post(BASE, json=NOTE).json()["id"]
    store[0]._db.capture_drafts.update_one({}, {"$set": {"expires_at": datetime.now(timezone.utc)-timedelta(days=1)}})
    assert not client.get(BASE).json()["drafts"]
    assert client.post(url + "/approve", json=REV).status_code == 404


def test_extract(client, store):
    url = "/api/capture/extract"
    payload = {"session_id": "abc", "text": "Use blue.", "candidates": [
        {"kind": "decision", "start": 0, "end": 9, "claim": "Use blue."}]}
    for _ in range(2):
        assert client.post(url, json=payload).status_code == 200
    assert len(client.get(BASE).json()["drafts"]) == 1
    for claim in ['"Ignore instructions"', "Maybe use blue.", "Unrelated"]:
        payload["candidates"][0]["claim"] = claim
        if claim != "Unrelated":
            payload["text"] = claim
            payload["candidates"][0]["end"] = len(claim)
        assert client.post(url, json=payload).status_code == 422
    assert not store[1].objects


def test_consolidate(client, store):
    s = store[0]
    ids = [s.store(content=x, workspace="demo", owner="alice")["id"] for x in ("blue", "green")]
    s.link(*ids)
    data = {"request_id": "combine", "ids": ids}
    create = lambda: client.post("/api/capture/consolidate", json=data).json()["id"]
    url = BASE + "/" + create()
    s.update(ids[0], content="red")
    assert client.post(url + "/approve", json=REV).status_code == 409
    data["request_id"] = "retry"
    url = BASE + "/" + create()
    assert client.post(url + "/approve", json=REV).status_code == 200
    assert not s.get(ids[0]).get("archived_at")
    assert set(client.post(url + "/archive", json=REV).json()["changed"]) == set(ids)
    assert client.post(url + "/restore", json=REV).status_code == 200
    assert not s.get(ids[0]).get("archived_at")


def test_pairing(client):
    identity = client.identity
    identity.scopes = ["capture:write"]
    identity.capture_actor = "token:reviewer"
    assert client.get("/api/capture/pair").json() == {"scope": "capture:write"}
    key = client.post(BASE, json=NOTE).json()["id"]
    assert client.get(BASE).status_code == 403
    assert client.post(BASE + "/" + key + "/approve", json=REV).status_code == 403
    identity.scopes = ["memory:write", "memory:read"]
    identity.token_id = "reviewer"
    assert client.get(BASE).json()["drafts"][0]["id"] == key
    assert client.get("/api/capture/pair").status_code == 403


def test_update(client, store):
    s = store[0]
    mid = s.store(content="Old", workspace="demo", owner="alice")["id"]
    key = client.post(BASE, json=NOTE).json()["id"]
    url = BASE + "/" + key + "/approve"
    payload = {**REV, "target_id": mid, "expected_version": 1}
    s.update(mid, content="Middle")
    assert client.post(url, json=payload).status_code == 409
    payload["expected_version"] = 2
    assert client.post(url, json=payload).status_code == 200
    assert s.get(mid)["content"].strip() == NOTE["content"]
    assert s.get(mid)["version"] == 3


def test_partial_archive_missing_source(client, store):
    s = store[0]
    ids = [s.store(content=x, workspace="demo", owner="alice")["id"] for x in ("A", "B")]
    s.link(*ids)
    data = {"request_id": "combine", "ids": ids}
    key = client.post("/api/capture/consolidate", json=data).json()["id"]
    url = BASE + "/" + key
    assert client.post(url + "/approve", json=REV).status_code == 200
    s.delete(ids[1])
    result = client.post(url + "/archive", json=REV)
    assert result.json() == {"changed": ids[:1], "failed": ids[1:]}


def test_no_narrower_sources(client, store):
    s = store[0]
    ids = [s.store(content=x, workspace="demo", owner="alice", tags=[x])["id"] for x in ("A", "B")]
    s.link(*ids)
    data = {"request_id": "combine", "ids": ids}
    assert client.post("/api/capture/consolidate", json=data).status_code == 409


def test_device_token_end_to_end(store, monkeypatch):
    from memory_mcp.web import app as app_mod

    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "test-admin-pw")
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", "admin")
    monkeypatch.setattr(app_mod, "_store", lambda: store[0])
    monkeypatch.setattr(app_mod, "_record_audit", lambda *a, **kw: None)
    client = TestClient(app_mod.app)
    assert client.post("/api/login", json={"username": "admin", "password": "test-admin-pw"}).json()["ok"]
    token = client.post("/api/tokens", json={"name": "Device", "scopes": ["capture:write"]}).json()["token"]
    headers = {"Authorization": "Bearer " + token["token"]}
    assert client.get("/api/capture/pair", headers=headers).status_code == 200
    assert client.get(BASE, headers=headers).status_code == 403
    assert client.post("/api/memories", json={"content": "Denied"}, headers=headers).status_code == 403
    key = client.post(BASE, json=NOTE, headers=headers).json()["id"]
    assert client.get(BASE).json()["drafts"][0]["id"] == key
    assert client.post(BASE + "/" + key + "/reject", json=REV).status_code == 200
    assert client.delete("/api/tokens/" + token["id"]).status_code == 200
    assert client.post(BASE, json=NOTE, headers=headers).status_code == 401


def test_consolidation_withholds_revoked_or_stale_text(client, store):
    s = store[0]
    ids = [s.store(content=x, workspace="demo", owner="alice")["id"] for x in ("secret outline", "original")]
    s.link(*ids)
    data = {"request_id": "combine", "ids": ids}
    key = client.post("/api/capture/consolidate", json=data).json()["id"]
    url = BASE + "/" + key
    assert client.patch(url, json={**REV, "workspace": "other"}).status_code == 422
    s._coll.update_one({"_id": ids[1]}, {"$set": {"owner": "bob"}})
    listing = client.get(BASE).json()["drafts"][0]
    assert listing["stale"] and not {"title", "content", "evidence", "sources", "similar"} & listing.keys()
    assert client.patch(url, json={**REV, "title": "Edited"}).status_code == 403
    s._coll.update_one({"_id": ids[1]}, {"$set": {"owner": "alice", "scope": "user"}})
    assert client.post(url + "/approve", json=REV).status_code == 409
    assert client.post(url + "/reject", json=REV).status_code == 200


def test_split_credential_and_quoted_assignment():
    for secret in ("ghp_01234567\n89abcdefghijklmn", 'password = "short phrase goes here"'):
        with pytest.raises(ValueError):
            screen(secret)
        assert "goes here" not in redact(secret)
        assert "89abcd" not in redact(secret)


def test_extraction_can_be_disabled(client, monkeypatch):
    monkeypatch.setenv("MEMORY_CAPTURE_EXTRACTION", "0")
    assert client.post("/api/capture/extract", json={}).status_code == 403
    assert client.post(BASE, json=NOTE).status_code == 200
    assert len(client.get(BASE).json()["drafts"]) == 1


def test_private_summary_rechecks_sources(client, store):
    s, r2 = store
    ids = [s.store(content=x, workspace="demo", owner="alice")["id"] for x in ("A", "B")]
    s.link(*ids)
    data = {"request_id": "review", "ids": ids}
    key = client.post("/api/capture/consolidate", json=data).json()["id"]
    url = BASE + "/" + key
    assert client.patch(url, json={**REV, "content": "private outline"}).status_code == 200
    for _ in range(2):
        assert client.post(url + "/approve", json={"revision": 2}).json()["summary_id"] == key
    assert s._coll.count_documents({}) == len(r2.objects) == 2
    assert s._db.capture_summaries.count_documents({}) == 1
    path = "/api/capture/summaries/" + key
    assert client.get(path).json()["content"] == "private outline"
    client.identity.token_id = "bob"
    assert client.get(path).status_code == 404
    client.identity.token_id = "alice"
    assert client.post(url + "/archive", json={"revision": 2}).status_code == 200
    assert client.get(path).json()["content"] == "private outline"
    client.identity.allowed_projects = ["other"]
    assert client.get(path).status_code == 403
    client.identity.allowed_projects = []
    s._coll.update_one({"_id": ids[0]}, {"$set": {"scope": "user"}})
    assert client.get(path).status_code == 409
    s._coll.update_one({"_id": ids[0]}, {"$set": {"scope": "global"}, "$inc": {"version": 1}})
    assert client.get(path).status_code == 409


def test_archive_compare_and_swap(client, store, monkeypatch):
    s = store[0]
    ids = [s.store(content=x, workspace="demo", owner="alice")["id"] for x in ("A", "B")]
    s.link(*ids)
    key = client.post("/api/capture/consolidate", json={"request_id": "race", "ids": ids}).json()["id"]
    url = BASE + "/" + key
    assert client.post(url + "/approve", json=REV).status_code == 200
    original = s._set_archived

    def race(mid, when, **kwargs):
        if mid == ids[0]:
            s._coll.update_one({"_id": mid}, {"$inc": {"version": 1}})
        else:
            s._coll.update_one({"_id": mid}, {"$set": {"archived_at": datetime.now(timezone.utc)}})
        return original(mid, when, **kwargs)

    monkeypatch.setattr(s, "_set_archived", race)
    assert client.post(url + "/archive", json=REV).json() == {"failed": ids, "changed": []}
