import pytest
from datetime import datetime, timezone

from memory_mcp.access import AccessDenied, MemoryAccessContext
from memory_mcp.store import Conflict


def decision(db, value, *, workspace="alpha", environment="dev", start="2024-01-01", **kwargs):
    return db.store(content=f"port {value}", type="decision", project=workspace,
                    metadata=dict(component="ui", key="ui.port", value=value, environment=environment,
                                  effective_at=start), **kwargs)


def ref(row):
    return {"id": row["id"], "version": row.get("version", 1)}


def test_current_filters_before_pagination(store):
    db, _ = store
    old = decision(db, 8080, pinned=True)
    new = decision(db, 8787, pinned=True)
    db._db.quality_edges.insert_one(dict(source=old["id"], target=new["id"], effective_at=datetime(2025,1,1)))
    assert [r["id"] for r in db.search("port", limit=1)] == [new["id"]]
    assert len(db.list(current_only=True)) == 1
    assert len(db.search("port", include_superseded=True)) == len(db.list()) == 2


def own(owner, write=True):
    from memory_mcp.web.api_tokens import AuthIdentity
    scopes = ["memory:read"] + (["memory:write"] if write else [])
    return MemoryAccessContext(AuthIdentity("token", "test", scopes, token_id=owner))


def resolve(db, a, b, action="supersede", **kwargs):
    from memory_mcp import quality
    return quality.resolve(db, "alpha", action=action, reason="reviewed", sources=[ref(a), ref(b)],
                           confirm=True, **kwargs)


def test_conflicts_recheck_versions_visibility_and_intervals(store, monkeypatch):
    from memory_mcp import quality
    db, _ = store
    a = decision(db, "8080", owner="a")
    b = decision(db, 8787, owner="b")
    decision(db, 8787, environment="prod")
    decision(db, 8787, workspace="beta")
    assert len(quality.conflicts(db, "alpha")["items"]) == 1
    assert quality.conflicts(db, "alpha", access=own("a"))["items"] == []
    with pytest.raises(AccessDenied):
        resolve(db, a, b, access=own("a"))
    resolve(db, a, b, "keep_both")
    assert not quality.conflicts(db, "alpha")["items"]
    with pytest.raises(Conflict):
        resolve(db, a, b)
    b = db.update(b["id"], content="changed")
    assert len(quality.conflicts(db, "alpha")["items"]) == 1
    b = db.update(b["id"], metadata={**b["metadata"], "value": " 8080 "})
    assert not quality.conflicts(db, "alpha")["items"]
    db.update(a["id"], metadata={**a["metadata"], "value": "9000", "effective_until": "2024-02-01"})
    db.update(b["id"], metadata={**b["metadata"], "effective_at": "2024-02-01"})
    assert not quality.conflicts(db, "alpha")["items"]


def test_release_gate_and_chain(store, monkeypatch):
    from memory_mcp import quality
    db, _ = store
    a = decision(db, 8080, owner="a")
    b = decision(db, 8787, owner="b", start="2024-06-01")
    preview = quality.resolve(db, "alpha", action="supersede", reason="test", sources=[ref(a), ref(b)])
    assert not preview["confirmed"] and len(db.search("port")) == 2
    resolve(db, a, b, effective_at="2024-06-01")
    def view(date):
        return [row["content"] for row in quality.history(db, "alpha", as_of=date, query="port")["items"]]
    assert view("2024-05-31") == ["port 8080"]
    assert view("2024-06-01") == ["port 8787"]
    assert b["id"] not in str(quality.timeline(db, "alpha", access=own("a")))
    resolve(db, a, b, "reverse")
    assert "port 8080" in view("2024-06-01")
    resolve(db, a, b)
    c = decision(db, 9999)
    resolve(db, b, c)
    with pytest.raises(Conflict):
        resolve(db, c, a)
    monkeypatch.setenv("MEMORY_CONFLICT_DETECTION", "0")
    assert [r["id"] for r in db.search("port")] == [c["id"]]
    assert quality.conflicts(db, "alpha")["enabled"] is False
    db.archive(c["id"])
    assert not db.search("port")
    assert quality.health(db, "alpha")["counts"]["unresolved"] > 0
    db.delete(c["id"])
    assert not db.search("port")
    assert quality.health(db, "alpha")["counts"]["unresolved"] > 0


def test_snapshot_dates_timeline_and_gaps(store):
    from memory_mcp import quality
    db, _ = store
    a = decision(db, 8080)
    db.update(a["id"], content="port 8787", metadata={**a["metadata"], "effective_at":"2024-06-01"})
    result = quality.history(db, "alpha", as_of="2024-05-01")
    assert result["items"][0]["content"] == "port 8080"
    db.restore(a["id"], 1)
    db.archive(a["id"])
    db.unarchive(a["id"])
    events = quality.timeline(db, "alpha")["items"]
    assert {"create","edit","restore","archive","unarchive","decision"} <= {e["kind"] for e in events}
    assert quality.timeline(db, "alpha", skip=2, limit=1)["items"] == events[2:3]
    db._history.delete_many({})
    assert quality.history(db, "alpha", as_of="2024-05-01")["gaps"]


def test_health_partial_and_versioned_feedback(store):
    from memory_mcp import quality
    db, _ = store
    a = decision(db, 8080, owner="a")
    b = decision(db, 8787, owner="b")
    db._db.context_events.insert_one(dict(workspace="alpha", sources=[ref(a)]))
    db._db.context_votes.insert_one(dict(memory_id=a["id"], version=1, vote="outdated"))
    queues = quality.health(db, "alpha", access=own("a"))
    assert queues["counts"]["outdated"] == 1 and queues["counts"]["unused"] == 0
    assert queues["counts"]["missing_embeddings"] == 1
    items = [{**ref(row), "action":"schedule", "review_at":"2024-02-02"} for row in (a,b)]
    assert quality.bulk(db, "alpha", access=own("a"), items=items, confirm=True)["failed"] == 1
    assert quality.health(db, "alpha", queue="overdue")["counts"]["overdue"] == 1
    assert quality.health(db, "alpha")["counts"]["outdated"] == 0
    with pytest.raises(Conflict):
        resolve(db, a, b)


def test_routes_fail_closed(store):
    from memory_mcp import quality
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    db, _ = store
    decision(db, 8080, owner="a")
    quality.register(app, lambda: db, lambda r: own("a",False) if r.headers.get("test") else None)
    client = TestClient(app)
    assert client.get("/api/quality/health?workspace=alpha").status_code == 403
    client.headers["test"] = "1"
    assert client.get("/api/quality/health?workspace=alpha").json()["counts"]["unused"] == 1
    assert client.post("/api/quality/bulk",json={"workspace":"alpha","items":[]}).status_code == 403
    assert client.get("/api/quality/history?workspace=alpha&as_of=bad").status_code == 400


def test_resume_edge_after_interrupted_review(store, monkeypatch):
    from memory_mcp import quality
    from pymongo.errors import AutoReconnect
    db, _ = store
    a = decision(db, 8080)
    b = decision(db, 8787)
    reviews = db._db.quality_reviews
    original = reviews.update_one
    def fail_final(query, update, **kwargs):
        if update.get("$set", {}).get("state") == "supersede":
            raise AutoReconnect()
        return original(query, update, **kwargs)
    monkeypatch.setattr(reviews, "update_one", fail_final)
    with pytest.raises(AutoReconnect):
        resolve(db, a, b)
    monkeypatch.setattr(reviews, "update_one", original)
    assert resolve(db, a, b)["confirmed"]
    assert db._db.quality_edges.count_documents({}) == 1
    assert quality.conflicts(db, "alpha")["items"] == []


def test_bulk_failure_and_dismissal(store):
    from memory_mcp import quality
    db, _ = store
    one = decision(db, 8080)
    two = decision(db, 8787)
    assert quality.bulk(db, "alpha", items=[
        {**ref(one), "action":"reembed"}, {**ref(two), "action":"dismiss"}], confirm=True)["failed"] == 1
    assert quality.health(db, "alpha")["counts"]["missing_embeddings"] == 1
    assert quality.health(db, "alpha", access=own("a"))["counts"]["missing_embeddings"] == 0


def test_effective_window_for_current_decisions(store):
    db, _ = store
    future = decision(db, 8787, start="2999-01-01")
    past = decision(db, 8080)
    db.update(past["id"], metadata={**past["metadata"], "effective_until":"2024-06-01"})
    assert not db.search("port")
    assert not db.list(current_only=True)
    assert len(db.search("port", include_superseded=True)) == 2


def test_reject_cross_workspace_and_merge_stale(store):
    from memory_mcp import quality
    db, _ = store
    a = decision(db, 8080)
    b = decision(db, 8787, workspace="beta")
    with pytest.raises(AccessDenied):
        resolve(db, a, b)
    b = db.update(b["id"], project="alpha")
    with pytest.raises(AccessDenied):
        resolve(db, a, b, access=own("a", False))
    resolve(db, a, b, "defer")
    assert quality.conflicts(db, "alpha")["items"][0]["state"] == "defer"
    resolve(db, a, b, "merge")
    assert db.get(a["id"])["archived_at"] and db.get(b["id"])["version"] == 3


def test_reviewed_merge_cannot_archive_a_changed_source(store, monkeypatch):
    db, _ = store
    old = decision(db, 8080)
    keep = decision(db, 8787)
    original = db.update
    def concurrent(mid, **kwargs):
        if mid == keep["id"]:
            original(old["id"], content="concurrent edit")
        return original(mid, **kwargs)
    monkeypatch.setattr(db, "update", concurrent)
    with pytest.raises(Conflict):
        resolve(db, old, keep, "merge")
    assert not db.get(old["id"]).get("archived_at")
