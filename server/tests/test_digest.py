from datetime import datetime, timezone, timedelta
from memory_mcp import digest
from memory_mcp.access import MemoryAccessContext
from memory_mcp.web.api_tokens import AuthIdentity


def test_schedule(store, monkeypatch):
    db, _ = store
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(digest,"clock", lambda: now)
    access = MemoryAccessContext(AuthIdentity("user","acct",["memory:read"],memory_access="all",
                                              principal_id="usr_a"))
    db.store(project="alpha", content="new rule", type="decision")
    db._coll.update_many({}, {"$set": {"updated_at": now-timedelta(hours=1)}})
    digest.schedule(db,"alpha","Asia/Kolkata",0,access=access)
    assert digest.due(db, "alpha", access=access)["counts"]["decisions"] == 1
    assert digest.due(db, "alpha", access=access) is None
    monkeypatch.setattr(digest,"clock", lambda: now + timedelta(days=2))
    digest.schedule(db,"alpha","UTC",0,enabled=False,access=access)
    assert digest.due(db, "alpha", access=access) is None


def test_background_prepares_and_rechecks(store, monkeypatch):
    db, _ = store
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(digest, "clock", lambda: now)
    access = MemoryAccessContext(AuthIdentity("user", "acct", ["memory:read"], memory_access="all",
                                              principal_id="usr_a"))
    db.store(project="alpha", content="private title", type="decision")
    db._coll.update_many({}, {"$set": {"updated_at": now-timedelta(hours=1)}})
    digest.schedule(db, "alpha", "UTC", 9, access=access)
    assert digest.run_pending(db, lambda p: access.identity) == 1
    assert digest.run_pending(db, lambda p: access.identity) == 0
    assert "private title" not in str(list(db._db.digest_deliveries.find()))
    assert digest.due(db,"alpha",access=access)["counts"]["decisions"] == 1
    assert digest.due(db,"alpha",access=access) is None
    monkeypatch.setattr(digest, "clock", lambda: now+timedelta(days=1))
    assert digest.run_pending(db, lambda p: None) == 0
    assert db._db.digest_settings.find_one()["enabled"] is False


def test_worker_retry_and_unsubscribe(store, monkeypatch):
    db,_=store
    access=MemoryAccessContext(AuthIdentity("user","acct",["memory:read"],memory_access="all",principal_id="usr_a"))
    digest.schedule(db,"alpha","UTC",0,access=access)
    original=digest.report
    def failure(*args,**kwargs):
        raise RuntimeError("offline")
    monkeypatch.setattr(digest,"report",failure)
    assert digest.run_pending(db,lambda p: access.identity)==0
    monkeypatch.setattr(digest,"report",original)
    assert digest.run_pending(db,lambda p: access.identity)==0
    digest.schedule(db,"alpha","UTC",0,enabled=False,access=access)
    assert digest.due(db,"alpha",access=access) is None


def test_workers_claim_once_and_timezone(store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    db,_=store
    current=[datetime(2027,11,7,5,30,tzinfo=timezone.utc)]
    monkeypatch.setattr(digest,"clock",lambda:current[0])
    access=MemoryAccessContext(AuthIdentity("user","acct",["memory:read"],memory_access="all",principal_id="usr_a"))
    db.store(project="alpha",content="decision",type="decision")
    db._coll.update_many({},{"$set":{"updated_at":current[0]-timedelta(hours=1)}})
    digest.schedule(db,"alpha","America/New_York",1,access=access)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:digest.run_pending(db,lambda p:access.identity),range(2)))
    assert sum(results)==1
    assert digest.due(db,"alpha",access=access)["counts"]["decisions"]==1
    # Repeated 01:30 during the daylight-saving transition stays the same local date.
    current[0]+=timedelta(hours=1)
    assert digest.run_pending(db,lambda p:access.identity)==0
    digest.schedule(db,"alpha","UTC",0,enabled=False,access=access)
    assert digest.due(db,"alpha",access=access) is None


def test_expired_worker_cannot_move_cursor(store, monkeypatch):
    db,_=store
    now=datetime.now(timezone.utc)
    monkeypatch.setattr(digest,"clock",lambda:now)
    access=MemoryAccessContext(AuthIdentity("user","acct",["memory:read"],memory_access="all",principal_id="usr_a"))
    digest.schedule(db,"alpha","UTC",0,access=access)
    original=digest.report
    def race(*args,**kwargs):
        db._db.digest_deliveries.update_one({},{"$set":{"lease":"another-worker"}})
        return original(*args,**kwargs)
    monkeypatch.setattr(digest,"report",race)
    assert digest.run_pending(db,lambda p:access.identity)==0
    assert "cursor" not in db._db.digest_settings.find_one()


def test_reschedule_and_unbound_admin(store):
    import pytest
    from memory_mcp.access import AccessDenied
    db,_=store
    admin=MemoryAccessContext(AuthIdentity("admin","root",[],principal_id="bootstrap:root"))
    with pytest.raises(AccessDenied):
        digest.schedule(db,"alpha","UTC",0,access=admin)
    user=MemoryAccessContext(AuthIdentity("user","acct",["memory:read"],memory_access="all",principal_id="usr_a"))
    db.store(project="alpha",type="decision",content="decision")
    digest.schedule(db,"alpha","UTC",0,access=user)
    assert digest.run_pending(db,lambda p:user.identity)==1
    digest.schedule(db,"alpha","UTC",0,access=user)
    assert digest.run_pending(db,lambda p:user.identity)==1
