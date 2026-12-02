"""Tests for memory archive / unarchive / purge and lifecycle filtering."""

from __future__ import annotations

import pytest

from memory_mcp import schema
from memory_mcp.store import NotFound


def test_archive_hides_from_default_list(store):
    s, _ = store
    a = s.store(content="keep me visible", title="active")
    b = s.store(content="hide this one", title="archived")
    s.archive(b["id"])

    active_ids = [r["id"] for r in s.list()]
    assert a["id"] in active_ids
    assert b["id"] not in active_ids

    archived_ids = [r["id"] for r in s.list(status="archived")]
    assert archived_ids == [b["id"]]

    all_ids = {r["id"] for r in s.list(status="all")}
    assert {a["id"], b["id"]} <= all_ids


def test_archive_excluded_from_search(store):
    s, _ = store
    a = s.store(content="postgres chosen", title="active")
    b = s.store(content="postgres rejected", title="archived")
    s.archive(b["id"])
    ids = [r["id"] for r in s.search("postgres")]
    assert a["id"] in ids
    assert b["id"] not in ids


def test_archive_keeps_content(store):
    s, _ = store
    m = s.store(content="body text stays", title="t")
    out = s.archive(m["id"])
    assert out["archived_at"]
    got = s.get(m["id"])
    assert "body text stays" in got["content"]


def test_unarchive_restores(store):
    s, _ = store
    m = s.store(content="x")
    s.archive(m["id"])
    out = s.unarchive(m["id"])
    assert out["archived_at"] is None
    assert m["id"] in [r["id"] for r in s.list()]


def test_archive_unknown_raises(store):
    s, _ = store
    with pytest.raises(NotFound):
        s.archive("does-not-exist")


def test_count_respects_status(store):
    s, _ = store
    s.store(content="a")
    b = s.store(content="b")
    s.archive(b["id"])
    assert s.count() == 1
    assert s.count(status="archived") == 1
    assert s.count(status="all") == 2


def test_stats_excludes_archived(store):
    s, _ = store
    s.store(content="a", type="note")
    b = s.store(content="b", type="note")
    s.archive(b["id"])
    st = s.stats()
    assert st["total"] == 1
    assert st["active"] == 1
    assert st["archived"] == 1
    assert st["by_type"].get("note") == 1
    assert sum(d["n"] for d in st["created_by_day"]) == 2


def test_purge_archived_removes_only_archived(store):
    s, r2 = store
    a = s.store(content="keep")
    b = s.store(content="drop")
    s.archive(b["id"])
    assert s.purge_archived() == 1
    assert s.count(status="all") == 1
    assert b["r2_key"] not in r2.objects
    assert a["id"] in [r["id"] for r in s.list()]


def test_purge_archived_scoped_by_owner(store):
    s, _ = store
    a = s.store(content="mine", owner="tok_1")
    b = s.store(content="theirs", owner="tok_2")
    s.archive(a["id"])
    s.archive(b["id"])
    # An own-only token must only purge its own archived memories.
    assert s.purge_archived(owner="tok_1") == 1
    assert s.count(status="all", owner="tok_1") == 0
    assert s.count(status="archived", owner="tok_2") == 1


def test_owner_filter(store):
    s, _ = store
    a = s.store(content="mine", owner="tok_1")
    b = s.store(content="theirs", owner="tok_2")
    mine = [r["id"] for r in s.list(owner="tok_1")]
    assert mine == [a["id"]]
    assert b["id"] not in mine
    assert a["id"] not in [r["id"] for r in s.list(owner="tok_2")]
    assert len(s.list()) == 2  # no owner filter → all


def test_frontmatter_roundtrip_owner(store):
    s, r2 = store
    m = s.store(content="body", owner="tok_x")
    md = r2.get_md(m["r2_key"])
    assert "owner: tok_x" in md
    meta, _body = schema.parse_markdown(md)
    assert meta["owner"] == "tok_x"
    # archived_at is an index-only field: present in the Mongo doc, not the .md
    # (archive/unarchive are Mongo-only and never rewrite R2).
    assert "archived_at" not in md
    assert s.get(m["id"], include_content=False)["archived_at"] is None
    s.archive(m["id"])
    assert s.get(m["id"], include_content=False)["archived_at"]
