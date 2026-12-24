"""Dashboard Today summary: counts, expiry window and access limits."""
from datetime import datetime, timedelta, timezone

from memory_mcp import today
from memory_mcp.access import MemoryAccessContext
from memory_mcp.capture import Draft, Inbox
from memory_mcp.retrieval import actor_key
from memory_mcp.web import auth
from memory_mcp.web.api_tokens import AuthIdentity


def who(name, *scopes):
    return MemoryAccessContext(AuthIdentity(
        "token", name, list(scopes or ("memory:read", "memory:write")), token_id=name))


def save(db, owner="a", agent="claude", **fields):
    return db.store(content="x", title=fields.pop("title", "t"), project="alpha",
                    owner=owner, agent=agent, **fields)["id"]


def test_counts_only_the_last_day_and_this_caller(store):
    db, _ = store
    save(db)
    save(db, agent="cursor")
    save(db, owner="b")
    old = save(db)
    db._coll.update_one({"_id": old}, {"$set": {
        "created_at": datetime.now(timezone.utc) - timedelta(days=2)}})
    db.archive(save(db))

    report = today.report(db, access=who("a"))
    assert report["added"] == 2
    assert report["by_agent"] == {"claude": 1, "cursor": 1}


def test_expiring_window_is_sorted_and_scoped(store):
    db, _ = store
    now = datetime.now(timezone.utc)
    later = save(db, title="later", expires_at=now + timedelta(days=6))
    soon = save(db, title="soon", expires_at=now + timedelta(days=1))
    save(db, title="outside", expires_at=now + timedelta(days=9))
    save(db, title="never")
    save(db, title="theirs", owner="b", expires_at=now + timedelta(days=1))

    expiring = today.report(db, access=who("a"))["expiring"]
    assert expiring["count"] == 2
    assert [item["id"] for item in expiring["items"]] == [soon, later]
    # The browser needs a time zone to show the right day.
    assert datetime.fromisoformat(expiring["items"][0]["expires_at"]).tzinfo


def test_drafts_are_private_and_need_write_access(store):
    db, _ = store
    a = who("a")
    Inbox(db, a, actor_key(a)).create(Draft(request_id="r1", title="t", content="body"))
    assert today.report(db, access=a)["drafts"] == 1
    assert today.report(db, access=who("b"))["drafts"] == 0
    assert today.report(db, access=who("a", "memory:read"))["drafts"] is None


def test_today_route_needs_read_scope():
    assert auth.required_scope("GET", "/api/today") == "memory:read"


def test_today_without_storage_is_a_clear_message(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from memory_mcp.web import app as app_mod

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    response = TestClient(app_mod.app, raise_server_exceptions=False).get("/api/today")
    assert response.status_code == 503
    assert "Storage isn't set up yet" in response.json()["error"]
