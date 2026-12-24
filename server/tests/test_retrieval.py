from datetime import datetime, timedelta, timezone
import pytest
from memory_mcp.context import build_context
from memory_mcp.retrieval import feedback, audit, adjustment
from memory_mcp.access import MemoryAccessContext, AccessDenied
from memory_mcp.web.api_tokens import AuthIdentity


def caller(name):
    return MemoryAccessContext(AuthIdentity("token", name, ["memory:read","memory:write"], token_id=name))


def test_event_scope(store, monkeypatch):
    db, _ = store
    mid = db.store(content="note text", project="alpha", owner="a")["id"]
    who = caller("a")
    monkeypatch.setenv("MEMORY_CONTEXT_EVENTS", "1")
    result = build_context(db, "note", workspace="alpha", access=who)
    rid = result["retrieval_id"]
    assert "note text" not in str(db._db.context_events.find_one())
    for vote in ["useful", "outdated"]:
        feedback(db, rid, mid, vote, access=who)
    assert db._db.context_votes.count_documents({}) == 1
    assert audit(db, access=who)["events"][0]["sources"][0]["id"] == mid
    with pytest.raises(AccessDenied):
        feedback(db, rid, mid, "useful", access=caller("b"))
    db.update(mid, content="changed")
    with pytest.raises(ValueError):
        feedback(db, rid, mid, "useful", access=who)
    monkeypatch.setenv("MEMORY_CONTEXT_EVENTS", "0")
    assert "retrieval_id" not in build_context(db, "changed", workspace="alpha")
    assert db._db.context_events.count_documents({}) == 1


def test_age():
    old = {"updated_at": (datetime.now(timezone.utc)-timedelta(days=365)).isoformat()}
    assert -.1 <= adjustment(old, "irrelevant") < 0
    assert adjustment(old, "useful") > 0
    assert adjustment({**old, "importance":"critical"}, None) == 0
    assert adjustment({**old, "pinned":True}, None) == 0


def test_unbound_oauth_and_archive_race(store):
    from memory_mcp.retrieval import actor_key
    from memory_mcp.store import Conflict
    user = AuthIdentity("oauth", "name", ["memory:read"], owner_key="oauth:name")
    with pytest.raises(AccessDenied):
        actor_key(MemoryAccessContext(user))
    db, _ = store
    row = db.store(content="stale")
    db.archive(row["id"])
    with pytest.raises(Conflict):
        db._set_archived(row["id"], datetime.now(timezone.utc), expected_version=1, expected_archived=False)


def test_opt_in_ranking_and_version_isolation(store, monkeypatch):
    from memory_mcp.retrieval import rank
    db,_=store
    rows=[{"id":"a","version":1}, {"id":"b","version":1}]
    access=caller("a")
    db._db.context_votes.insert_one({"actor":"token:a","memory_id":"b","version":1,
                                    "vote":"useful","expires_at":datetime.now(timezone.utc)+timedelta(days=1)})
    monkeypatch.setenv("MEMORY_CONTEXT_EVENTS","1")
    assert rank(db, rows, access) == rows
    monkeypatch.setenv("MEMORY_CONTEXT_RERANK","1")
    assert rank(db, rows, access)[0]["id"] == "b"
    assert [r["id"] for r in rank(db, rows, caller("other"))] == ["a","b"]
    assert rank(db, [rows[0], {**rows[1], "version":2}], access)[0]["id"] == "a"
    monkeypatch.setenv("MEMORY_CONTEXT_EVENTS","0")
    assert rank(db, rows, access) == rows
