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
    a = s.store(content="alpha body", title="Alpha", type="decision", tags=["t1"], scope="global",
                pinned=True, importance="critical", expires_at="2099-01-01T00:00:00Z")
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
    assert got["pinned"] and got["importance"] == "critical"
    assert got["expires_at"].startswith("2099")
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


def test_quality_roundtrip_and_index_integrity(store, cfg):
    from memory_mcp import quality
    db, fake = store
    a = db.store(content="port 8080", project="alpha", owner="me",
                 type="decision", metadata={"effective_at":"2024-01-01", "value":8080})
    b = db.store(content="port 8787", project="alpha", type="decision",
                 metadata={"effective_at":"2024-06-01", "value":8787})
    a = db.link(a["id"], b["id"])
    quality.resolve(db, "alpha", action="supersede", reason="migrate",
                    sources=[a, b], effective_at="2024-06-01", confirm=True)
    other = db.store(content="archived")
    db.archive(other["id"])
    data = backup.export_bytes(cfg, store=db)
    dest = _fresh_store(cfg)
    damaged = _rewrite_zip(data, lambda name, body: body.replace(b"8787", b"9999") if name == "index.json" else body)
    with pytest.raises(backup.BackupError, match="checksum"):
        backup.import_bytes(cfg, damaged, store=dest)
    assert dest.count() == 0
    fake.objects.clear()
    result = backup.import_bytes(cfg, data, store=dest)
    assert result["count"] == 3 and not result["errors"]
    assert [r["id"] for r in dest.search("port")] == [b["id"]]
    assert dest.get(other["id"])["archived_at"]
    assert dest.get(a["id"])["related_ids"] == [b["id"]]
    assert dest.get(a["id"])["owner"] == "me"
    assert dest.get(a["id"])["version"] == 2
    assert dest.get(b["id"])["metadata"]["value"] == 8787
    assert quality.history(dest, "alpha", as_of="2024-02-01")["items"][0]["content"] == "port 8080"
    quality.resolve(dest, "alpha", action="reverse", reason="rollback", sources=[a,b], confirm=True)
    assert len(dest.search("port")) == 2


PASSPHRASE = "example recovery fixture only"


def _isolated(cfg):
    from conftest import FakeR2
    dest = _fresh_store(cfg)
    dest._r2 = FakeR2(cfg)
    return dest


def test_operator_preserves_private_data_and_rechecks_access(store, cfg, monkeypatch):
    from memory_mcp import continuity, system_backup
    from memory_mcp.access import AccessDenied, MemoryAccessContext
    from memory_mcp.capture import Inbox, Missing
    from memory_mcp.collaboration import Collaboration
    from memory_mcp.web.api_tokens import AuthIdentity

    s, _ = store
    db = s._db
    token = MemoryAccessContext(AuthIdentity("token", "owner", ["memory:read", "memory:write"],
                                             token_id="owner"))
    a, b = [s.store(content=text, workspace="alpha", access=token) for text in ("first", "second")]
    s.link(a["id"], b["id"], access=token)
    key = continuity.save(s, dict(workspace="alpha", objective="private handoff", next_action="resume",
                                  session_id="x", request_id="one", sources=[{"id": b["id"], "version": 1}]),
                          access=token)["id"]
    lesson = continuity.record(s, "alpha", "preference", {"rule":"use blue", "reason":"contrast",
                                                           "evidence": b["id"]}, access=token)
    inbox = Inbox(s, token, "token:owner")
    summary = inbox.consolidate("combine", [a["id"], b["id"]])["id"]
    inbox.approve(summary, 1)
    group = db.workspaces.insert_one({"slug":"alpha", "status":"active"}).inserted_id
    people = {}
    for name in ("alice", "bob"):
        uid = "usr_" + name
        db.users.insert_one({"_id": name, "username": name, "principal_id": uid, "role": "editor",
                             "password_hash": "sensitive", "disabled": 0})
        people[uid] = AuthIdentity("user", name, ["memory:read", "memory:write"],
                                   principal_id=uid, memory_access="all")
    db.api_tokens.insert_one({"_id": "owner", "hash": "sensitive"})
    db.collaboration_groups.insert_one({"_id": group, "revision": 3, "pending": {"usr_old":"viewer"},
                                        "members":{"usr_alice":"manager","usr_bob":"editor"}})
    monkeypatch.setenv("MEMORY_COLLABORATION","1")
    monkeypatch.setenv("MEMORY_ORG_AUTH","1")
    api = Collaboration(db, "alpha", people.get)
    bob = MemoryAccessContext(people["usr_bob"])
    private = api.execute(bob, "create", content="private note")
    api.execute(bob, "preview-share", id=private["id"], version=1)
    raw = system_backup.export_bytes(s, PASSPHRASE)
    assert b"private note" not in raw and b"private handoff" not in raw
    with zipfile.ZipFile(io.BytesIO(backup.export_bytes(cfg, store=s))) as public:
        for name in public.namelist():
            assert b"private note" not in public.read(name)
            assert b"private handoff" not in public.read(name)
    dest = _isolated(cfg)
    report = system_backup.restore_bytes(dest, raw, PASSPHRASE)
    assert not report["applied"] and not dest._db.list_collection_names() and not dest._r2.objects
    assert system_backup.restore_bytes(dest, raw, PASSPHRASE, apply=True)["applied"]
    restored = dest._db
    assert restored.users.find_one({"_id":"bob"})["principal_id"] == "usr_bob"
    assert restored.users.find_one({"disabled":0}) is None
    assert restored.users.find_one({"password_hash":{"$exists":True}}) is None
    assert not restored.api_tokens.find_one({})
    assert not restored.collaboration_groups.find_one({})["pending"]
    assert "preview" not in restored.collaboration_records.find_one({})
    api = Collaboration(restored, "alpha", people.get)
    assert api.execute(bob, "read", id=private["id"])["content"] == "private note"
    with pytest.raises(AccessDenied):
        api.execute(MemoryAccessContext(people["usr_alice"]), "read", id=private["id"])
    monkeypatch.delenv("MEMORY_ORG_AUTH")
    assert [r["id"] for r in dest.related(lesson["id"], access=token)] == [b["id"]]
    assert "private handoff" in continuity.resume(dest, key, access=token)["brief"]
    assert "first" in Inbox(dest, token, "token:owner").summary(summary)["content"]
    with pytest.raises(Missing):
        Inbox(dest, token, "token:other").summary(summary)
    with pytest.raises(AccessDenied):
        continuity.resume(dest, key)
    assert dest.get_version(a["id"], 1)["content"] == "first"
    assert dest.get(a["id"])["owner"] == "owner"
    assert dest.update(b["id"], content="updated", expected_version=1)["version"] == 2
    with pytest.raises(backup.BackupError):
        system_backup.restore_bytes(dest, raw, PASSPHRASE, apply=True)


def test_operator_corruption_before_writes_and_cli_file_permissions(store, cfg, tmp_path, monkeypatch):
    from memory_mcp import system_backup
    from typer import Typer
    from typer.testing import CliRunner

    s, fake = store
    s.store(content="example")
    app = Typer()
    runner = CliRunner()
    system_backup.register_cli(app, lambda: s)
    monkeypatch.setenv("MEMORY_BACKUP_PASSPHRASE", PASSPHRASE)
    path = tmp_path / "snapshot.mem"
    assert runner.invoke(app, ["system-backup", str(path)]).exit_code == 0
    raw = path.read_bytes()
    assert path.stat().st_mode & 0o077 == 0
    assert runner.invoke(app, ["system-backup", str(path)]).exit_code != 0
    assert raw == path.read_bytes()
    dest = _isolated(cfg)
    for data, password in [(raw[:-1], PASSPHRASE), (raw, "another invalid password"),
                           (raw[:80] + b"bad" + raw[83:], PASSPHRASE)]:
        with pytest.raises(backup.BackupError):
            system_backup.restore_bytes(dest, data, password, apply=True)
        assert not dest._db.list_collection_names() and not dest._r2.objects
    dest._r2.objects["unrelated"] = b"do not touch"
    with pytest.raises(backup.BackupError):
        system_backup.restore_bytes(dest, raw, PASSPHRASE, apply=True)
    fake.objects.clear()
    with pytest.raises(backup.BackupError):
        system_backup.export_bytes(s, PASSPHRASE)


def test_operator_resume_only_matching_interrupted_archive(store, cfg, monkeypatch):
    from memory_mcp import system_backup
    s, _ = store
    s.store(content="before interruption")
    s.store(content="after interruption")
    raw = system_backup.export_bytes(s, PASSPHRASE)
    other = system_backup.export_bytes(s, PASSPHRASE)
    dest = _isolated(cfg)
    original = dest._r2.put_md
    def interrupted(*args, **kwargs):
        if dest._r2.objects:
            raise R2Error("simulated interruption")
        return original(*args, **kwargs)
    monkeypatch.setattr(dest._r2, "put_md", interrupted)
    with pytest.raises(backup.BackupError):
        system_backup.restore_bytes(dest, raw, PASSPHRASE, apply=True)
    assert len(dest._r2.objects) == 1
    monkeypatch.setattr(dest._r2, "put_md", original)
    with pytest.raises(backup.BackupError):
        system_backup.restore_bytes(dest, other, PASSPHRASE, apply=True)
    system_backup.restore_bytes(dest, raw, PASSPHRASE, apply=True)
    assert len(dest._r2.objects) == dest.count() == 2


def test_operator_deactivates_digest_and_stages_records_before_publish(store, cfg, monkeypatch):
    import mongomock
    from pymongo.errors import AutoReconnect
    from memory_mcp import system_backup
    s, _ = store
    s.store(content="alpha")
    s.store(content="bravo")
    settings = {"_id":"digest", "actor":"user:usr_bob", "principal":"usr_bob", "zone":"UTC",
                "hour":2, "workspace":"alpha", "enabled":True, "revision":"revision"}
    s._db.digest_settings.insert_one(settings)
    s._db.digest_deliveries.insert_one({"_id":"today", "state":"ready"})
    data = system_backup.export_bytes(s, PASSPHRASE)
    dest = _isolated(cfg)
    original = mongomock.collection.Collection.update_one
    def fail_final(self, query, update, **kw):
        if update.get("$setOnInsert", {}).get("content") == "bravo":
            raise AutoReconnect()
        return original(self, query, update, **kw)
    with monkeypatch.context() as patch:
        patch.setattr(mongomock.collection.Collection, "update_one", fail_final)
        with pytest.raises(backup.BackupError):
            system_backup.restore_bytes(dest, data, PASSPHRASE, apply=True)
    assert not dest._coll.find_one({})
    assert not dest._db.digest_settings.find_one({})
    system_backup.restore_bytes(dest, data, PASSPHRASE, apply=True)
    assert dest.count() == 2
    assert dest._db.digest_settings.find_one({}) == {**settings, "enabled":False}
    assert not dest._db.digest_deliveries.find_one({})
    assert not dest._db.system_restore_journal.find_one({})


def test_recovery_marker_blocks_default_clients(cfg):
    import mongomock
    from memory_mcp import mongo_db
    from memory_mcp.store import MemoryStore, StoreError
    client = mongomock.MongoClient()
    client[cfg.mongodb_db].system_restore_journal.insert_one({"_id":"restore", "digest":"interrupted"})
    mongo_db.bind_test_client(client, cfg.mongodb_db)
    with pytest.raises(StoreError, match="recovery"):
        MemoryStore(cfg, mongo_client=client)
    with pytest.raises(mongo_db.StoreUnavailable, match="recovery"):
        mongo_db.get_db()
    operator = MemoryStore(cfg, mongo_client=client, recovery=True)
    assert operator._db.system_restore_journal.count_documents({}) == 1


def test_operator_binds_new_bucket_etag_and_rejects_mid_snapshot_changes(store, cfg, monkeypatch):
    from memory_mcp import system_backup
    s, fake = store
    mid = s.store(content="original")["id"]
    s._coll.update_one({"_id":mid}, {"$set":{"r2_etag":"legacy-upload-etag"}})
    raw = system_backup.export_bytes(s, PASSPHRASE)
    dest = _isolated(cfg)
    system_backup.restore_bytes(dest, raw, PASSPHRASE, apply=True)
    assert dest.update(mid, content="edited", expected_version=1)["version"] == 2
    original = fake.get_md
    def changed(key):
        s._coll.update_one({"_id":mid}, {"$set":{"owner":"revoked"}})
        return original(key)
    monkeypatch.setattr(fake, "get_md", changed)
    with pytest.raises(backup.BackupError, match="changed"):
        system_backup.export_bytes(s, PASSPHRASE)


def test_operator_disposable_replica_and_object_store(cfg, monkeypatch):
    """Fresh source and destination only. No application config, credentials or remote endpoints."""
    from dataclasses import replace
    from os import environ
    from uuid import uuid4
    from pymongo import MongoClient
    from memory_mcp import continuity, system_backup
    from memory_mcp.store import MemoryStore

    mongo_port = environ.get("MEMORY_TEST_REPLICA_PORT")
    if not mongo_port:
        pytest.skip("set MEMORY_TEST_REPLICA_PORT for disposable loopback MongoDB")
    minio_port = environ.get("MEMORY_TEST_MINIO_PORT")
    if not minio_port:
        from conftest import FakeR2
        monkeypatch.setattr("memory_mcp.store.R2Client", FakeR2)
    with MongoClient("127.0.0.1", int(mongo_port), directConnection=True,
                     serverSelectionTimeoutMS=3000) as client:
        hello = client.admin.command("hello")
        assert hello.get("setName") and hello.get("isWritablePrimary")
        stores = []
        try:
            for _ in range(2):
                name = "memory-drill-" + uuid4().hex
                isolated = replace(cfg, mongodb_db=name, r2_bucket=name,
                                   r2_access_key_id=environ.get("MEMORY_TEST_MINIO_USER", "minioadmin"),
                                   r2_secret_access_key=environ.get("MEMORY_TEST_MINIO_PASSWORD", "minioadmin"),
                                   r2_endpoint=f"http://127.0.0.1:{int(minio_port or 1)}")
                instance = MemoryStore(isolated, mongo_client=client)
                instance._r2.create_bucket()
                stores.append(instance)
            source, dest = stores
            row = source.store(project="alpha", content="local example", owner="alice")
            handoff = continuity.save(source, dict(workspace="alpha", objective="check local example",
                                                  next_action="retry", session_id="x", request_id="x"))
            wid = source._db.workspaces.insert_one({"slug":"alpha","status":"active"}).inserted_id
            source._db.users.insert_one({"_id":"alice","principal_id":"usr_alice","disabled":0})
            source._db.collaboration_groups.insert_one({"_id":wid,"members":{"usr_alice":"manager"},
                                                        "pending":{},"revision":1})
            source._db.collaboration_records.insert_one({"group":wid,"content":"private",
                                                        "creator":"usr_alice","visibility":"personal"})
            data = system_backup.export_bytes(source, PASSPHRASE)
            with pytest.raises(backup.BackupError):
                system_backup.restore_bytes(dest, data[:-1], PASSPHRASE, apply=True)
            assert not dest._db.list_collection_names() and not dest._r2.list_md("")
            result = system_backup.restore_bytes(dest, data, PASSPHRASE, apply=True)
            assert result["objects"] == 2
            assert dest.get(row["id"])["owner"] == "alice"
            assert dest.update(row["id"], content="edited", expected_version=1)["version"] == 2
            assert "check local example" in continuity.resume(dest, handoff["id"])["brief"]
            assert dest._db.collaboration_records.find_one({"group":wid})["content"] == "private"
            assert dest._db.users.find_one({"principal_id":"usr_alice"})["disabled"]
            assert dest.search("private") == []
        finally:
            for instance in stores:
                client.drop_database(instance._db.name)
                if minio_port:
                    for path in instance._r2.list_md(""):
                        instance._r2.delete(path)
                    instance._r2._s3.delete_bucket(Bucket=instance._cfg.r2_bucket)
