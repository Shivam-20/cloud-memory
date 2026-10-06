"""Tests for memory version history + restore."""

from __future__ import annotations

import pytest

from memory_mcp.store import NotFound


def test_update_creates_history(store):
    s, _ = store
    a = s.store(content="v1 body", title="t")
    s.update(a["id"], content="v2 body")
    s.update(a["id"], content="v3 body")

    versions = s.history(a["id"])
    assert [v["version"] for v in versions] == [2, 1]  # newest first
    assert s.get(a["id"])["content"].strip() == "v3 body"


def test_get_version_and_restore(store):
    s, _ = store
    a = s.store(content="original", title="t")
    s.update(a["id"], content="changed")

    assert "original" in s.get_version(a["id"], 1)["content"]
    s.restore(a["id"], 1)
    assert "original" in s.get(a["id"])["content"]
    # the state we restored away from is snapshotted as v2
    assert s.get_version(a["id"], 2)["content"].strip() == "changed"


def test_get_version_missing(store):
    s, _ = store
    a = s.store(content="x")
    with pytest.raises(NotFound):
        s.get_version(a["id"], 99)


def test_history_empty(store):
    s, _ = store
    a = s.store(content="x")
    assert s.history(a["id"]) == []
