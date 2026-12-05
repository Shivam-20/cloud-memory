"""Tests for tag management (rename/merge/delete) and bulk edit."""

from __future__ import annotations

import pytest

from memory_mcp.store import StoreError


def test_list_tags_counts(store):
    s, _ = store
    s.store(content="a", tags=["auth", "backend"])
    s.store(content="b", tags=["auth"])
    s.store(content="c", tags=["db"])
    counts = {t["tag"]: t["count"] for t in s.list_tags()}
    assert counts == {"auth": 2, "backend": 1, "db": 1}


def test_list_tags_ignores_archived(store):
    s, _ = store
    s.store(content="a", tags=["auth"])
    b = s.store(content="b", tags=["auth"])
    s.archive(b["id"])
    assert {t["tag"]: t["count"] for t in s.list_tags()} == {"auth": 1}


def test_rename_tag_merges_and_rewrites_r2(store):
    s, r2 = store
    a = s.store(content="content a", tags=["auth", "old"])
    b = s.store(content="content b", tags=["old"])
    assert s.rename_tag("old", "auth") == 2
    assert s.get(a["id"], include_content=False)["tags"] == ["auth"]
    assert s.get(b["id"], include_content=False)["tags"] == ["auth"]
    # R2 frontmatter rewritten
    md = r2.get_md(a["r2_key"])
    assert "tags: [auth]" in md


def test_rename_tag_dedupes(store):
    s, _ = store
    a = s.store(content="a", tags=["auth", "old"])
    s.rename_tag("old", "auth")
    assert s.get(a["id"], include_content=False)["tags"] == ["auth"]


def test_rename_tag_requires_new_name(store):
    s, _ = store
    with pytest.raises(StoreError):
        s.rename_tag("auth", "   ")


def test_delete_tag(store):
    s, _ = store
    a = s.store(content="a", tags=["auth", "backend"])
    assert s.delete_tag("auth") == 1
    assert s.get(a["id"], include_content=False)["tags"] == ["backend"]


def test_bulk_edit_add_remove_tags_and_scope(store):
    s, _ = store
    a = s.store(content="a", tags=["x"], scope="global")
    b = s.store(content="b", tags=["y"])
    res = s.bulk_edit([a["id"], b["id"]], add_tags=["new"], remove_tags=["x"], scope="project")
    assert res["count"] == 2 and not res["errors"]
    da = s.get(a["id"], include_content=False)
    assert "new" in da["tags"] and "x" not in da["tags"]
    assert da["scope"] == "project"


def test_bulk_edit_updates_r2_etag_and_version(store):
    s, r2 = store
    a = s.store(content="a", tags=["before"])
    before_version = a["version"]
    result = s.bulk_edit([a["id"]], add_tags=["after"])
    updated = s.get(a["id"], include_content=False)
    head = r2.head(a["r2_key"])
    assert result["count"] == 1
    assert updated["version"] == before_version + 1
    assert updated["r2_etag"] == head["etag"]
    assert "tags: [before, after]" in r2.get_md(a["r2_key"])


def test_retag_conflict_preserves_concurrent_r2_body(store, monkeypatch):
    from memory_mcp.store import Conflict

    s, r2 = store
    a = s.store(content="a", tags=["old"])
    original_put = r2.put_md

    def race(key, body, *, if_match=None, if_none_match=None):
        if if_match is not None:
            r2.put_md(key, "concurrent winner\n")
        return original_put(
            key, body, if_match=if_match, if_none_match=if_none_match
        )

    monkeypatch.setattr(r2, "put_md", race)
    with pytest.raises(Conflict, match="changed concurrently"):
        s.rename_tag("old", "new")
    assert s.get(a["id"], include_content=False)["tags"] == ["old"]
    assert r2.get_md(a["r2_key"]) == "concurrent winner\n"


def test_bulk_edit_invalid_scope_raises(store):
    s, _ = store
    a = s.store(content="a")
    with pytest.raises(StoreError):
        s.bulk_edit([a["id"]], scope="bogus")


def test_bulk_edit_owner_guard(store):
    s, _ = store
    a = s.store(content="a", owner="tok_1")
    res = s.bulk_edit([a["id"]], add_tags=["z"], owner="tok_2")
    assert res["count"] == 0
    assert res["errors"][0]["error"] == "forbidden"
