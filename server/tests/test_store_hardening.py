"""Store enum errors, id checks, regex escape, frontmatter quoting."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from memory_mcp import schema
from memory_mcp.store import StoreError


def test_invalid_type_raises(store) -> None:
    s, _ = store
    with pytest.raises(StoreError, match="invalid type"):
        s.store(content="hi", type="bogus")


def test_invalid_scope_raises(store) -> None:
    s, _ = store
    with pytest.raises(StoreError, match="invalid scope"):
        s.store(content="hi", scope="galaxy")


def test_duplicate_memory_id_raises(store) -> None:
    s, _ = store
    created = s.store(content="one", memory_id="abc_123")
    assert created["id"] == "abc_123"
    with pytest.raises(StoreError, match="already exists"):
        s.store(content="two", memory_id="abc_123")


def test_bad_memory_id_rejected(store) -> None:
    s, _ = store
    with pytest.raises(StoreError, match="memory_id"):
        s.store(content="x", memory_id="../etc/passwd")


def test_search_regex_specials_do_not_error(store) -> None:
    s, _ = store
    s.store(content="hello world", title="t")
    res = s.search(".*(")
    assert isinstance(res, list)
    res2 = s.search("(a+)+")
    assert isinstance(res2, list)


def test_frontmatter_quotes_colon_and_comma_tags() -> None:
    meta = {
        "id": "abc",
        "title": "Foo: bar",
        "type": "note",
        "tags": ["auth, jwt", "backend"],
        "scope": "global",
        "created_at": datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc),
        "expires_at": None,
    }
    md = schema.render_markdown(meta, "body")
    parsed, body = schema.parse_markdown(md)
    assert parsed["title"] == "Foo: bar"
    assert parsed["tags"] == ["auth, jwt", "backend"]
    assert body.strip() == "body"
