"""Tests for the core MemoryStore: CRUD + search with mongomock + FakeR2."""

from __future__ import annotations

import pytest

from memory_mcp.store import NotFound, StoreError


def test_store_and_get_roundtrip(store):
    s, fake_r2 = store
    created = s.store(content="Decided on JWT for auth.", title="Auth decision",
                      type="decision", tags=["auth", "backend"], scope="project",
                      project="myapp", agent="claude")
    mid = created["id"]
    assert created["type"] == "decision"
    assert created["tags"] == ["auth", "backend"]
    assert created["r2_key"].endswith(f"{mid}.md")
    # R2 object exists at the canonical key.
    assert created["r2_key"] in fake_r2.objects

    got = s.get(mid)
    assert "Decided on JWT" in got["content"]
    # get() returns only the body, not the frontmatter.
    assert "---" not in got["content"]
    assert "type: decision" not in got["content"]
    # The .md in R2 carries the frontmatter.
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
    with pytest.raises(StoreError):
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


def test_search_text_and_filters(store):
    s, _ = store
    s.store(content="Use Postgres for the main DB.", type="decision", tags=["db"], project="a")
    s.store(content="Use Redis for caching.", type="decision", tags=["db", "cache"], project="b")
    s.store(content="Pick a colour palette.", type="note", tags=["ui"], project="a")

    # Text search.
    res = s.search("postgres")
    assert len(res) == 1
    assert "Postgres" in res[0]["snippet"]

    # Filter by tag.
    res = s.search("", tags=["cache"])
    assert len(res) == 1
    assert res[0]["tags"] == ["db", "cache"]

    # Filter by project + type.
    res = s.search("", project="a", type="decision")
    assert len(res) == 1
    # Previews exclude full content but include a snippet.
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
    """When searching with a non-empty query, results include a 'score' key.

    In mongomock (test) mode the score is None (no $text support); in production
    with real MongoDB it would be a non-zero float from the text index.
    """
    s, _ = store
    s.store(content="Postgres is great", type="decision", tags=["db"])
    res = s.search("postgres")
    assert len(res) == 1
    assert "score" in res[0]
    # Mongomock fallback: score is None (no text index). Real MongoDB would
    # project a non-zero float here.
    assert res[0]["score"] is None

    # Empty query (match-all) should NOT include score.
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
    assert updated["r2_etag"] != old_etag  # rewritten
    md = fake_r2.get_md(key)
    assert "new body" in md
    assert "new title" in md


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
    # Mongo gone.
    with pytest.raises(NotFound):
        s.get(mid)
    # R2 gone.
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
    assert st["by_type"]["note"] == 2
    assert st["by_type"]["task"] == 1
    assert st["by_scope"]["global"] == 2
    assert st["by_scope"]["project"] == 1


def test_ping(store):
    s, _ = store
    assert s.ping() is True
