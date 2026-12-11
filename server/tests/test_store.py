"""Tests for the core MemoryStore: CRUD + search with mongomock + FakeR2."""

from __future__ import annotations

import pytest

from memory_mcp.organization import OrganizationValidationError
from memory_mcp.store import Conflict, NotFound, StoreError


def test_store_and_get_roundtrip(store):
    s, fake_r2 = store
    created = s.store(content="Decided on JWT for auth.", title="Auth decision",
                      type="decision", tags=["auth", "backend"], scope="project",
                      project="myapp", agent="claude")
    mid = created["id"]
    assert created["type"] == "decision"
    assert created["tags"] == ["auth", "backend"]
    assert created["r2_key"].endswith(f"{mid}.md")
    assert created["r2_key"] in fake_r2.objects

    got = s.get(mid)
    assert "Decided on JWT" in got["content"]
    assert "---" not in got["content"]
    assert "type: decision" not in got["content"]
    md = fake_r2.get_md(created["r2_key"])
    assert md.startswith("---\n")
    assert "type: decision" in md
    assert "tags: [auth, backend]" in md
    assert "title: Auth decision" in md


def test_store_requires_content(store):
    s, _ = store
    with pytest.raises(StoreError):
        s.store(content="   ")


def test_invalid_type_raises(store):
    s, _ = store
    with pytest.raises(StoreError, match="invalid type"):
        s.store(content="hi", type="bogus")


def test_invalid_scope_raises(store):
    s, _ = store
    with pytest.raises(StoreError):
        s.store(content="hi", scope="bogus")


def test_duplicate_memory_id_raises(store):
    s, _ = store
    a = s.store(content="first", memory_id="mem_abc")
    assert a["id"] == "mem_abc"
    with pytest.raises(StoreError):
        s.store(content="second", memory_id="mem_abc")


def test_bad_memory_id_rejected(store):
    s, _ = store
    for bad in ("", "has space", "contains/slash", "x" * 65, "emoji😀"):
        with pytest.raises(StoreError):
            s.store(content="hi", memory_id=bad)


def test_search_regex_specials_do_not_error(store):
    s, _ = store
    s.store(content="a+b(c) [x] *y* ?", title="literal", tags=["a+b"])
    # Regex metacharacters must be escaped, not treated as a pattern.
    res = s.search("( ) [ ] * + ?")
    assert isinstance(res, list)
    # A query of just a regex special char must not throw / match everything.
    res2 = s.search("[")
    assert isinstance(res2, list)


def test_frontmatter_quotes_colon_and_comma_tags(store):
    s, fake_r2 = store
    created = s.store(content="body", title="Title: with colon", tags=["a,b", "c:d"])
    md = fake_r2.get_md(created["r2_key"])
    assert 'title: "Title: with colon"' in md
    assert 'tags: ["a,b", "c:d"]' in md
    # Round-trips back exactly.
    got = s.get(created["id"])
    assert got["title"] == "Title: with colon"
    assert got["tags"] == ["a,b", "c:d"]


def test_workspace_alias_filters_conflicts_and_unassigned(store):
    s, _ = store
    s._db.workspaces.insert_one({"slug": "team-x", "aliases": ["Old Team"], "state": "active"})
    canonical = s.store(content="canonical workspace", workspace="Old Team")
    legacy = s.store(content="legacy project", project="Old Team")
    unassigned = s.store(content="unassigned")
    # Simulate a pre-migration document with a legacy project alias.
    s._coll.update_one({"_id": legacy["id"]}, {"$set": {"project": "Old Team"}, "$unset": {"workspace_slug": ""}})
    # Projectless legacy records must not be mixed with project-bearing records
    # when the caller explicitly selects __unassigned__.
    s._coll.update_one({"_id": unassigned["id"]}, {"$unset": {"workspace_slug": ""}})

    ids = {row["id"] for row in s.list(workspace="team-x", status="all")}
    assert ids == {canonical["id"], legacy["id"]}
    assert {row["id"] for row in s.list(workspace="Old Team", status="all")} == ids
    assert {row["id"] for row in s.list(workspace="__unassigned__", status="all")} == {unassigned["id"]}
    with pytest.raises(OrganizationValidationError, match="different workspaces"):
        s.resolve_workspace_input("team-x", "other")


def test_store_and_update_accept_workspace(store):
    s, _ = store
    created = s.store(content="workspace assigned", workspace="team-x")
    assert created["project"] == "team-x"
    updated = s.update(created["id"], workspace="another-team")
    assert updated["project"] == "another-team"


def test_archived_workspaces_are_hidden_by_default_and_not_writable(store):
    s, _ = store
    memory = s.store(content="will be archived", workspace="old-team")
    s._db.workspaces.insert_one({"slug": "old-team", "aliases": ["Old Team"], "status": "archived"})

    assert s.list(workspace="old-team")  # Explicit workspace access remains available.
    assert all(row["id"] != memory["id"] for row in s.list())
    assert s.count() == 0
    assert s.count(include_archived_workspaces=True) == 1
    with pytest.raises(OrganizationValidationError, match="archived"):
        s.store(content="new", workspace="Old Team")
    with pytest.raises(OrganizationValidationError, match="archived"):
        s.update(memory["id"], workspace="old-team")


def test_update_can_unassign_workspace_via_safe_versioned_path(store, monkeypatch):
    s, fake_r2 = store
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    created = s.store(content="assigned", workspace="alpha")
    updated = s.update(created["id"], unassign_workspace=True)
    assert updated["workspace_slug"] is None
    assert updated["project"] is None
    assert updated["organization_schema_version"] == 1
    markdown = fake_r2.get_md(f"memories/{created['id']}.md")
    assert "project: null" in markdown


def test_tag_match_any_and_all(store):
    s, _ = store
    both = s.store(content="both tags", tags=["one", "two"])
    one = s.store(content="one tag", tags=["one"])
    assert {row["id"] for row in s.list(tags=["one", "two"], tag_match="any")} == {
        both["id"], one["id"]
    }
    assert {row["id"] for row in s.search("", tags=["one", "two"], tag_match="all")} == {
        both["id"]
    }
    assert s.count(tags=["one", "two"], tag_match="all") == 1
    with pytest.raises(StoreError, match="tag_match"):
        s.list(tags=["one"], tag_match="invalid")


def test_search_text_and_filters(store):
    s, _ = store
    s.store(content="Use Postgres for the main DB.", type="decision", tags=["db"], project="a")
    s.store(content="Use Redis for caching.", type="decision", tags=["db", "cache"], project="b")
    s.store(content="Pick a colour palette.", type="note", tags=["ui"], project="a")

    res = s.search("postgres")
    assert len(res) == 1
    assert "Postgres" in res[0]["snippet"]

    res = s.search("", tags=["cache"])
    assert len(res) == 1
    assert res[0]["tags"] == ["db", "cache"]

    res = s.search("", project="a", type="decision")
    assert len(res) == 1
    assert "content" not in res[0]
    assert "snippet" in res[0]


def test_search_returns_previews_without_content(store):
    s, _ = store
    s.store(content="A long piece of content " * 20, title="big")
    res = s.search("long")
    assert len(res) == 1
    assert "content" not in res[0]
    assert "snippet" in res[0]


def test_search_with_query_includes_score_key(store):
    s, _ = store
    s.store(content="Postgres is great", type="decision", tags=["db"])
    res = s.search("postgres")
    assert len(res) == 1
    assert "score" in res[0]
    assert res[0]["score"] is None

    res = s.search("")
    assert "score" not in res[0]


def test_update_rewrites_r2_and_index(store):
    s, fake_r2 = store
    created = s.store(content="original body", title="orig", tags=["t1"])
    mid = created["id"]
    key = created["r2_key"]
    old_etag = created["r2_etag"]

    updated = s.update(mid, content="new body", tags=["t2"], title="new title")
    assert updated["title"] == "new title"
    assert updated["tags"] == ["t2"]
    assert updated["r2_etag"] != old_etag
    md = fake_r2.get_md(key)
    assert "new body" in md
    assert "new title" in md
    assert created["version"] == 1
    assert updated["version"] == 2


def test_update_version_conflict(store):
    s, _ = store
    created = s.store(content="one", title="v")
    mid = created["id"]
    s.update(mid, content="two", expected_version=1)
    with pytest.raises(Conflict, match="version mismatch"):
        s.update(mid, content="three", expected_version=1)
    got = s.get(mid)
    assert "two" in got["content"]
    assert got["version"] == 2


def test_conflict_restore_is_etag_guarded(store, monkeypatch):
    """A lost CAS race must not clobber the concurrent winner's R2 body."""
    s, fake_r2 = store

    def lose_cas_race(mid, key, winner_body):
        def racing_update(filt, update, return_document=None):
            # The concurrent winner commits just before our conditional update.
            etag, _ = fake_r2.put_md(key, winner_body)
            s._coll.update_one({"_id": mid}, {"$set": {"version": 9, "r2_etag": etag}})
            return None  # our compare-and-swap loses

        monkeypatch.setattr(s._coll, "find_one_and_update", racing_update)

    # Stale snapshot: the winner wrote a body we never saw → leave it alone.
    a = s.store(content="one", title="stale")
    key_a = a["r2_key"]
    lose_cas_race(a["id"], key_a, "winner body\n")
    with pytest.raises(Conflict, match="version mismatch"):
        s.update(a["id"], content="our losing body", expected_version=1)
    assert "winner body" in fake_r2.get_md(key_a)
    assert "our losing body" not in fake_r2.get_md(key_a)

    # Current snapshot: winner committed the body we snapshotted → restore it.
    b = s.store(content="two", title="fresh")
    key_b = b["r2_key"]
    snapshot = fake_r2.get_md(key_b)
    lose_cas_race(b["id"], key_b, snapshot)
    with pytest.raises(Conflict, match="version mismatch"):
        s.update(b["id"], content="our losing body 2", expected_version=1)
    assert fake_r2.get_md(key_b) == snapshot


def test_conditional_rollback_does_not_overwrite_newer_r2_body(store):
    import hashlib

    s, fake_r2 = store
    created = s.store(content="original", title="rollback")
    mid, key = created["id"], created["r2_key"]
    snapshot = fake_r2.get_md(key)
    fake_r2.put_md(key, "concurrent winner\n")
    s._restore_r2_snapshot(
        mid,
        key,
        snapshot,
        expected_etag=hashlib.md5(b"our losing body\n").hexdigest(),
    )
    assert fake_r2.get_md(key) == "concurrent winner\n"


def test_recover_completes_mutation_after_mongo_commit_failure(store, monkeypatch):
    from memory_mcp.store import StoreError

    s, fake_r2 = store
    created = s.store(content="before", title="recover")

    def fail_commit(*args, **kwargs):
        raise RuntimeError("simulated process interruption after R2 write")

    with monkeypatch.context() as patch:
        patch.setattr(s._coll, "find_one_and_update", fail_commit)
        patch.setattr(s, "_restore_r2_snapshot", lambda *args, **kwargs: False)
        with pytest.raises(StoreError, match="Failed to update index"):
            s.update(created["id"], content="after")

    assert s._mutations.find_one({"_id": created["id"]})
    result = s.recover_mutations(created["id"])
    assert result == {"recovered": [created["id"]], "cleared": [], "errors": []}
    current = s.get(created["id"])
    assert current["content"].strip() == "after"
    assert s.repair_report()["consistent"] is True


def test_recover_clears_mutation_when_r2_is_still_old(store):
    import hashlib

    s, _ = store
    created = s.store(content="unchanged")
    body = s._r2.get_md(created["r2_key"])
    s._mutations.insert_one(
        {
            "_id": created["id"],
            "phase": "prepared",
            "r2_key": created["r2_key"],
            "old_body_hash": hashlib.sha256(body.encode()).hexdigest(),
            "new_body_hash": "not-the-current-body",
        }
    )
    result = s.recover_mutations(created["id"])
    assert result == {"recovered": [], "cleared": [created["id"]], "errors": []}


def test_delete_does_not_remove_memory_changed_after_read(store, monkeypatch):
    from memory_mcp.store import Conflict

    s, fake_r2 = store
    created = s.store(content="keep me")
    original_delete = s._coll.delete_one

    def race(delete_filter):
        s._coll.update_one(
            {"_id": created["id"]}, {"$inc": {"version": 1}}
        )
        return original_delete(delete_filter)

    monkeypatch.setattr(s._coll, "delete_one", race)
    with pytest.raises(Conflict, match="changed concurrently"):
        s.delete(created["id"])
    assert s.get(created["id"])["content"].strip() == "keep me"
    assert fake_r2.get_md(created["r2_key"])


def test_unconditional_update_uses_version_cas(store, monkeypatch):
    """Updates without expected_version must still lose a racing write."""
    s, fake_r2 = store
    created = s.store(content="orig", title="uncond")
    mid, key = created["id"], created["r2_key"]
    s.update(mid, content="winner body", expected_version=1)

    def racing_update(filt, update, return_document=None):
        # A concurrent writer commits version 3 and its R2 body first.
        etag, _ = fake_r2.put_md(key, "winner body 2\n")
        s._coll.update_one({"_id": mid}, {"$set": {"version": 3, "r2_etag": etag}})
        return None

    monkeypatch.setattr(s._coll, "find_one_and_update", racing_update)
    with pytest.raises(Conflict, match="version mismatch"):
        s.update(mid, content="our losing body")
    assert "winner body 2" in fake_r2.get_md(key)
    assert "our losing body" not in fake_r2.get_md(key)


def test_create_race_keeps_winner_r2_object(store, monkeypatch):
    s, fake_r2 = store
    from pymongo.errors import DuplicateKeyError

    mid = "0123456789abcdef0123456789abcdef"
    created = s.store(content="winner body", title="w", memory_id=mid)
    key = created["r2_key"]

    # Our create saw no doc (stale read) and loses the insert to the winner.
    real_find_one = s._coll.find_one
    state = {"stale": 0}

    def stale_find_one(filt, *a, **k):
        if filt == {"_id": mid} and state["stale"] == 0:
            state["stale"] += 1
            return None
        return real_find_one(filt, *a, **k)

    def losing_insert(doc):
        raise DuplicateKeyError("duplicate key")

    monkeypatch.setattr(s._coll, "find_one", stale_find_one)
    monkeypatch.setattr(s._coll, "insert_one", losing_insert)

    with pytest.raises(StoreError):
        s.store(content="loser body", title="l", memory_id=mid)
    assert key in fake_r2.objects


def test_create_failure_retains_orphan_for_repair(store, monkeypatch):
    s, fake_r2 = store
    from pymongo.errors import DuplicateKeyError

    mid = "fedcba9876543210fedcba9876543210"
    monkeypatch.setattr(
        s._coll, "insert_one", lambda doc: (_ for _ in ()).throw(DuplicateKeyError("dup"))
    )
    with pytest.raises(StoreError):
        s.store(content="orphan body", title="o", memory_id=mid)
    # No winner indexed, so the object is left for `memory repair`, not deleted.
    assert f"memories/{mid}.md" in fake_r2.objects
    with pytest.raises(NotFound):
        s.get(mid)


def test_repair_report_consistent(store):
    s, _ = store
    s.store(content="fine", title="ok")
    report = s.repair_report()
    assert report["consistent"] is True
    assert report["docs"] == 1
    assert report["missing_objects"] == []
    assert report["etag_mismatch"] == []
    assert report["orphan_objects"] == []


def test_repair_report_detects_inconsistencies_without_mutating(store):
    s, fake_r2 = store
    missing = s.store(content="gone", title="missing")
    tampered = s.store(content="tampered", title="tampered")
    fake_r2.objects.pop(missing["r2_key"])
    fake_r2.objects[tampered["r2_key"]] = b"--- changed ---\n"
    fake_r2.objects["memories/orphan000000000000000000000000.md"] = b"---\norphan\n"

    before_docs = s._coll.count_documents({})
    report = s.repair_report()

    assert report["consistent"] is False
    assert [m["id"] for m in report["missing_objects"]] == [missing["id"]]
    assert [m["id"] for m in report["etag_mismatch"]] == [tampered["id"]]
    assert report["orphan_objects"] == [
        {"r2_key": "memories/orphan000000000000000000000000.md"}
    ]
    # Read-only: no indexing, deletion, or R2 rewrite happened.
    assert s._coll.count_documents({}) == before_docs
    assert missing["r2_key"] not in fake_r2.objects
    assert fake_r2.objects[tampered["r2_key"]] == b"--- changed ---\n"


def test_get_nonexistent_raises(store):
    s, _ = store
    with pytest.raises(NotFound):
        s.get("nope")


def test_delete_removes_from_both(store):
    s, fake_r2 = store
    created = s.store(content="ephemeral", title="e")
    mid = created["id"]
    key = created["r2_key"]
    s.delete(mid)
    with pytest.raises(NotFound):
        s.get(mid)
    assert key not in fake_r2.objects


def test_list_filters_and_order(store):
    s, _ = store
    s.store(content="m1", type="note", scope="global", project="x")
    s.store(content="m2", type="task", scope="project", project="x")
    s.store(content="m3", type="note", scope="global", project="y")

    by_project = s.list(project="x")
    assert len(by_project) == 2
    notes = s.list(type="note")
    assert len(notes) == 2
    assert all(r["type"] == "note" for r in notes)


def test_stats_counts(store):
    s, _ = store
    s.store(content="a", type="note", scope="global")
    s.store(content="b", type="task", scope="global")
    s.store(content="c", type="note", scope="project", project="p1")
    st = s.stats()
    assert st["total"] == 3
    assert st["active"] == 3
    assert st["archived"] == 0
    assert st["by_type"]["note"] == 2
    assert st["by_type"]["task"] == 1
    assert st["by_scope"]["global"] == 2
    assert st["by_scope"]["project"] == 1
    assert st["by_agent"].get("unset", 0) == 3
    assert len(st["created_by_day"]) == 30
    assert sum(d["n"] for d in st["created_by_day"]) == 3
    assert any(d["n"] for d in st["created_by_day"])


def test_ping(store):
    s, _ = store
    assert s.ping() is True
