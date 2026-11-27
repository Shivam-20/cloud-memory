"""Tests for zip export / import round-trip."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from memory_mcp import backup
from memory_mcp.r2 import R2Error


def test_export_import_roundtrip(store, cfg):
    s, _fake = store
    a = s.store(content="alpha body", title="Alpha", type="decision", tags=["t1"], scope="global")
    b = s.store(content="beta body", title="Beta", type="note")
    s.archive(b["id"])  # archived memories are included in the export

    data = backup.export_bytes(cfg, store=s)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert {"index.json", "manifest.json"} <= set(z.namelist())
        assert f"memories/{a['id']}.md" in z.namelist()
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["version"] == backup.EXPORT_VERSION
        assert manifest["count"] == 2
        entry = next(e for e in manifest["entries"] if e["id"] == a["id"])
        body = z.read(entry["path"])
        assert entry["bytes"] == len(body)
        assert entry["sha256"] == backup._sha256(body)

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


def _rewrite_zip(data: bytes, mutate) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(
        out, "w", zipfile.ZIP_DEFLATED
    ) as dest:
        for info in src.infolist():
            replacement = mutate(info.filename, src.read(info.filename))
            if replacement is not None:
                dest.writestr(info.filename, replacement)
    return out.getvalue()


def _fresh_store(cfg):
    import mongomock  # type: ignore[import-not-found]

    from memory_mcp import store as store_mod

    return store_mod.MemoryStore(cfg, mongo_client=mongomock.MongoClient())


def test_export_fails_when_any_r2_object_is_missing(store, cfg, monkeypatch):
    s, fake_r2 = store
    s.store(content="kept")
    s.store(content="lost")
    original = fake_r2.get_md

    def fail_second(key):
        if list(fake_r2.objects).index(key) == 1:
            raise R2Error("simulated missing object")
        return original(key)

    monkeypatch.setattr(fake_r2, "get_md", fail_second)
    with pytest.raises(backup.BackupError):
        backup.export_bytes(cfg, store=s)


def test_import_rejects_missing_member_before_writing(store, cfg):
    s, _fake = store
    s.store(content="alpha", title="Alpha")
    data = backup.export_bytes(cfg, store=s)
    damaged = _rewrite_zip(
        data,
        lambda name, body: None if name.startswith("memories/") else body,
    )
    dest = _fresh_store(cfg)
    with pytest.raises(backup.BackupError, match="missing"):
        backup.import_bytes(cfg, damaged, store=dest)
    assert dest.count() == 0


def test_import_rejects_checksum_mismatch_before_writing(store, cfg):
    s, _fake = store
    s.store(content="alpha")
    data = backup.export_bytes(cfg, store=s)
    damaged = _rewrite_zip(
        data,
        lambda name, body: body.replace(b"alpha", b"omega")
        if name.startswith("memories/")
        else body,
    )
    dest = _fresh_store(cfg)
    with pytest.raises(backup.BackupError, match="checksum"):
        backup.import_bytes(cfg, damaged, store=dest)
    assert dest.count() == 0


def test_import_rejects_manifest_count_mismatch(store, cfg):
    s, _fake = store
    s.store(content="alpha")
    data = backup.export_bytes(cfg, store=s)

    def bump_manifest(name, body):
        if name != "manifest.json":
            return body
        manifest = json.loads(body)
        manifest["count"] += 1
        return json.dumps(manifest).encode()

    dest = _fresh_store(cfg)
    with pytest.raises(backup.BackupError, match="count"):
        backup.import_bytes(cfg, _rewrite_zip(data, bump_manifest), store=dest)
    assert dest.count() == 0


def test_import_rejects_oversized_archive(store, cfg, monkeypatch):
    s, _fake = store
    s.store(content="alpha")
    data = backup.export_bytes(cfg, store=s)
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 20)
    with pytest.raises(backup.BackupError, match="MiB"):
        backup.import_bytes(cfg, data, store=_fresh_store(cfg))


def test_import_rejects_oversized_member(store, cfg, monkeypatch):
    s, _fake = store
    s.store(content="alpha")
    data = backup.export_bytes(cfg, store=s)
    monkeypatch.setattr(backup, "MAX_MEMBER_BYTES", 10)
    with pytest.raises(backup.BackupError, match="per-member"):
        backup.import_bytes(cfg, data, store=_fresh_store(cfg))


def test_legacy_archive_requires_non_strict_and_reports_substitutions(store, cfg):
    legacy = io.BytesIO()
    with zipfile.ZipFile(legacy, "w") as z:
        z.writestr(
            "manifest.json",
            json.dumps({"version": 1, "count": 1, "exported_at": "2026-01-01"}),
        )
        z.writestr(
            "index.json",
            json.dumps([{"id": "legacy1", "title": "Legacy", "snippet": "fallback body"}]),
        )
    data = legacy.getvalue()

    dest = _fresh_store(cfg)
    with pytest.raises(backup.BackupError, match="strict=False"):
        backup.import_bytes(cfg, data, store=dest)
    assert dest.count() == 0

    res = backup.import_bytes(cfg, data, store=dest, strict=False)
    assert res["count"] == 1
    assert any("missing" in err["error"] for err in res["errors"])
    assert "fallback body" in dest.get("legacy1")["content"]
