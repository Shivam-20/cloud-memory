"""Tests for explicit memory links (related_ids) + the link graph."""

from __future__ import annotations

import pytest

from memory_mcp.store import NotFound, StoreError


def test_link_and_related(store):
    s, _ = store
    a = s.store(content="a", title="A")
    b = s.store(content="b", title="B")
    s.link(a["id"], b["id"])
    assert s.get(a["id"], include_content=False)["related_ids"] == [b["id"]]
    assert [r["id"] for r in s.related(a["id"])] == [b["id"]]
    # incoming link shows on b as well
    assert [r["id"] for r in s.related(b["id"])] == [a["id"]]


def test_unlink(store):
    s, _ = store
    a = s.store(content="a")
    b = s.store(content="b")
    s.link(a["id"], b["id"])
    s.unlink(a["id"], b["id"])
    assert s.get(a["id"], include_content=False)["related_ids"] == []


def test_link_self_rejected(store):
    s, _ = store
    a = s.store(content="a")
    with pytest.raises(StoreError):
        s.link(a["id"], a["id"])


def test_link_missing_target(store):
    s, _ = store
    a = s.store(content="a")
    with pytest.raises(NotFound):
        s.link(a["id"], "nope")


def test_link_preserved_through_update(store):
    s, _ = store
    a = s.store(content="a")
    b = s.store(content="b")
    s.link(a["id"], b["id"])
    s.update(a["id"], content="a v2")
    assert s.get(a["id"], include_content=False)["related_ids"] == [b["id"]]


def test_graph(store):
    s, _ = store
    a = s.store(content="a", title="A")
    b = s.store(content="b", title="B")
    s.link(a["id"], b["id"])
    g = s.graph()
    assert {a["id"], b["id"]} <= {n["id"] for n in g["nodes"]}
    assert {"from": a["id"], "to": b["id"]} in g["edges"]
    s.archive(b["id"])
    g_active = s.graph(status="active")
    assert b["id"] not in {n["id"] for n in g_active["nodes"]}
    g_all = s.graph(status="all")
    assert {a["id"], b["id"]} <= {n["id"] for n in g_all["nodes"]}
