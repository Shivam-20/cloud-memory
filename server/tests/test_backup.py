"""Tests for zip export / import round-trip."""

from __future__ import annotations

import io
import zipfile

from memory_mcp import backup


def test_export_import_roundtrip(store, cfg):
    s, _fake = store
    a = s.store(content="alpha body", title="Alpha", type="decision", tags=["t1"], scope="global")
    b = s.store(content="beta body", title="Beta", type="note")
    s.archive(b["id"])  # archived memories are included in the export

    data = backup.export_bytes(cfg, store=s)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert {"index.json", "manifest.json"} <= set(z.namelist())
        assert f"memories/{a['id']}.md" in z.namelist()

    # Import into a fresh DB (same in-memory R2 via the patched R2Client).
    import mongomock  # type: ignore[import-not-found]

    from memory_mcp import store as store_mod

    s2 = store_mod.MemoryStore(cfg, mongo_client=mongomock.MongoClient())
    res = backup.import_bytes(cfg, data, store=s2)
    assert res["count"] == 2
    assert set(res["imported"]) == {a["id"], b["id"]}
    got = s2.get(a["id"])
    assert "alpha body" in got["content"]
    assert got["tags"] == ["t1"]
    assert got["type"] == "decision"


def test_import_skips_existing(store, cfg):
    s, _fake = store
    a = s.store(content="only")
    data = backup.export_bytes(cfg, store=s)
    res = backup.import_bytes(cfg, data, store=s)
    assert res["count"] == 0
    assert res["skipped"] == [a["id"]]
