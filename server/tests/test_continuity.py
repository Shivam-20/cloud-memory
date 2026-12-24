import json
import pytest
from memory_mcp import continuity as c
from memory_mcp.access import AccessDenied, MemoryAccessContext
from memory_mcp.web.api_tokens import AuthIdentity


def who(name):
    return MemoryAccessContext(AuthIdentity("token", name, ["memory:read","memory:write"], token_id=name))


DATA = dict(session_id="session", request_id="one", workspace="alpha", objective="ship oauth",
            next_action="fix tests", tests=["failed test_login"], files=["app.py"],
            branch="feature", commit="abc", dirty=True)


def test_handoff(store):
    db, r2 = store
    a = who("a")
    assert c.save(db, DATA, access=a, preview=True)["audience"] and not r2.objects
    one = c.save(db, DATA, access=a)
    assert c.save(db, DATA, access=a)["id"] == one["id"]
    assert len(r2.objects) == 1
    with pytest.raises(ValueError):
        c.save(db, {**DATA,"objective":"other"}, access=a)
    with pytest.raises(AccessDenied):
        c.resume(db, one["id"], access=who("b"))
    report = c.resume(db, one["id"], current={"branch":"main","commit":"def","files":[]}, access=a)
    assert all(word in str(report) for word in ("app.py","failed test_login","branch","dirty","fix tests"))
    assert report["token_count"] <= 3000
    two = c.save(db, {**DATA,"request_id":"two"}, access=a)
    assert two["sequence"] == 2
    assert c.sessions(db, "alpha", access=a)["sessions"][0]["id"] == two["id"]
    c.complete(db, two["id"], access=a)
    assert not c.sessions(db, "alpha", access=a)["sessions"]


def test_handoff_sources(store):
    db, _ = store
    source = db.store(content="oauth",project="alpha",owner="a")
    data = {**DATA, "sources":[{"id":source["id"],"version":1}]}
    one = c.save(db, data, access=who("a"))
    db.update(source["id"],content="new version")
    assert c.resume(db, one["id"], access=who("a"))["changed_sources"]
    db.archive(source["id"])
    with pytest.raises(AccessDenied):
        c.resume(db, one["id"], access=who("a"))


@pytest.mark.parametrize("bad", [{"files":["../file"]},{"files":["/etc/passwd"]},{"raw_diff":"secret"},
                                   {"objective":"Bearer " + "q"*35}])
def test_screened(store,bad):
    with pytest.raises(ValueError):
        c.save(store[0], {**DATA, **bad})
    assert not store[1].objects


def test_onboard(store):
    db, _ = store
    assert c.onboard(db,"alpha")["missing"]
    fields = dict(symptom="bad login",cause="clock drift",fix="sync time",verification="passed",prevention="monitor")
    lesson = c.record(db,"alpha","lesson",fields)
    assert db.search("bad login")[0]["id"] == lesson["id"]
    report = c.onboard(db,"alpha",token_budget=512)
    assert "clock drift" in report["brief"] and lesson["id"] in report["brief"]
    assert report["token_count"] <= 512
    with pytest.raises(ValueError):
        c.record(db,"alpha","lesson",{})


def test_history_and_evidence_follow_current_permissions(store):
    db, _ = store
    mid = db.store(content="old", project="old", owner="a")["id"]
    db.update(mid, project="new", content="published")
    restricted = who("a")
    restricted.identity.allowed_projects = ["new"]
    assert not db.history(mid, access=restricted)
    with pytest.raises(AccessDenied):
        db.get_version(mid, 1, access=restricted)
    source = db.store(content="source", project="new", owner="b")["id"]
    fields = {"rule":"Run tests", "reason":"quality", "evidence":source}
    saved = c.record(db, "new", "preference", fields)
    assert source not in db.download(saved["id"])["markdown"]
    assert source not in str(db.get(saved["id"]))
    assert db.related(saved["id"])[0]["id"] == source
    assert db.related(saved["id"], owner="a") == []
