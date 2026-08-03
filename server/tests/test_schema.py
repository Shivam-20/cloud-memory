"""Tests for schema: frontmatter render/parse round-trip and view helpers."""

from __future__ import annotations

from datetime import datetime, timezone

from memory_mcp import schema


def test_render_parse_roundtrip():
    meta = {
        "id": "abc",
        "type": "decision",
        "tags": ["auth", "backend"],
        "scope": "project",
        "project": "myapp",
        "agent": "claude",
        "source": "https://example.com/x",
        "created_at": datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 8, 4, 12, 5, tzinfo=timezone.utc),
        "expires_at": None,
    }
    body = "# Use JWT\n\nDecided on JWT (RS256)."
    md = schema.render_markdown(meta, body)
    assert md.startswith("---\n")
    assert "type: decision" in md
    assert "tags: [auth, backend]" in md
    assert "expires_at: null" in md

    parsed_meta, parsed_body = schema.parse_markdown(md)
    assert parsed_meta["id"] == "abc"
    assert parsed_meta["type"] == "decision"
    assert parsed_meta["tags"] == ["auth", "backend"]
    assert parsed_meta["expires_at"] is None
    assert parsed_body.strip() == body.strip()


def test_parse_tolerates_missing_frontmatter():
    meta, body = schema.parse_markdown("just body")
    assert meta == {}
    assert body == "just body"


def test_parse_handles_empty_list():
    meta, _ = schema.parse_markdown("---\ntags: []\n---\nbody")
    assert meta["tags"] == []


def test_public_view_drops_embedding_and_stringifies_id():
    doc = {
        "_id": "abc",
        "embedding": [0.1, 0.2],
        "type": "note",
        "created_at": datetime(2026, 8, 4, tzinfo=timezone.utc),
    }
    view = schema.public_view(doc)
    assert view["id"] == "abc"
    assert "embedding" not in view
    assert view["created_at"].startswith("2026-08-04T00:00:00")


def test_snippet_truncates_and_flattens():
    text = "line one\n\nline two " + ("x" * 200)
    snip = schema.snippet(text, length=40)
    assert "\n" not in snip
    assert len(snip) <= 40


def test_build_index_doc_validates_enums():
    doc = schema.build_index_doc(
        memory_id="m1", content="hi", title="t", type_="bogus", tags=["a"],
        scope="bogus", project="p", agent=None, source=None, metadata={},
        r2_etag="e", bytes_=2,
        created_at=datetime(2026, 8, 4, tzinfo=timezone.utc),
        updated_at=datetime(2026, 8, 4, tzinfo=timezone.utc),
        expires_at=None,
    )
    assert doc["type"] == schema.DEFAULT_TYPE
    assert doc["scope"] == schema.DEFAULT_SCOPE
    assert doc["embedding"] is None
    assert doc["r2_key"] == "memories/m1.md"


def test_r2_key_for():
    assert schema.r2_key_for("abc") == "memories/abc.md"
