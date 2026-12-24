"""Offline, local-operator snapshots. Never expose these through HTTP or MCP.

The authenticated envelope covers both Mongo BSON and exact R2 Markdown.
Restoration is insert-only into an isolated database and bucket. Account
credentials, invitations and transient sharing capabilities never travel.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path

from bson import BSON
from bson.errors import BSONError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from pymongo.errors import PyMongoError
import typer

from . import schema
from .backup import BackupError, MAX_ARCHIVE_BYTES
from .r2 import R2Error
from .store import StoreError, _validate_id

_MAGIC = b"MEMORY-SYSTEM-1\0"
_JOURNAL = "system_restore_journal"
_COLLECTIONS = (
    "workspaces", "tag_definitions", "saved_views", "users", "digest_settings",
    "collaboration_groups", "collaboration_records", "capture_summaries",
    "handoff_sequences", "handoffs", "record_evidence",
    "quality_edges", "quality_events", "quality_reviews", "quality_dismissals",
)
_ACCOUNT_FIELDS = (
    "_id", "username", "principal_id", "role", "permissions", "created_at",
    "workspace_access", "allowed_workspaces", "full_name", "email", "note",
)


def _collections(store):
    mapping = {name: store._db[name] for name in _COLLECTIONS}
    mapping.update(history=store._history, memories=store._coll)
    if len({coll.name for coll in mapping.values()}) != len(mapping):
        raise BackupError("Ordinary memory collection conflicts with a protected collection")
    return mapping


def _cipher(passphrase, salt):
    if not isinstance(passphrase, str) or len(passphrase.strip()) < 16:
        raise BackupError("Use an independent backup passphrase of at least 16 characters")
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=3)
    return AESGCM(kdf.derive(passphrase.encode()))


def _snapshot(store):
    db = store._db
    if (db.memory_mutations.find_one({}) or db[_JOURNAL].find_one({})
            or db.handoffs.find_one({"state": "pending"})
            or db.quality_reviews.find_one({"pending": {"$exists": True}})):
        raise BackupError("Complete interrupted writes before taking a snapshot")
    rows = {}
    size = 0
    for name, coll in _collections(store).items():
        rows[name] = []
        for doc in coll.find().sort("_id", 1):
            if name == "users":
                doc = {k: doc[k] for k in _ACCOUNT_FIELDS if k in doc}
                doc["disabled"] = 1
            elif name == "digest_settings":
                doc["enabled"] = False
            elif name == "collaboration_groups":
                doc["pending"] = {}
            elif name == "collaboration_records":
                doc.pop("preview", None)
            size += len(BSON.encode(doc))
            if size > MAX_ARCHIVE_BYTES:
                raise BackupError("Snapshot exceeds the size limit")
            rows[name].append(doc)
    # Do not recover deleted memories through discarded history or review excerpts.
    ids = {d["_id"] for d in rows["memories"]}
    for name in ("history", "quality_events"):
        rows[name] = [d for d in rows[name] if d["memory_id"] in ids]
    rows["record_evidence"] = [d for d in rows["record_evidence"] if d["_id"] in ids]
    rows["quality_edges"] = [d for d in rows["quality_edges"] if d["source"] in ids]
    rows["quality_reviews"] = [d for d in rows["quality_reviews"]
                               if all(r["id"] in ids for r in d.get("sources", []))]
    return rows


def _objects(rows):
    result = {}
    for name in ("memories", "handoffs"):
        for doc in rows[name]:
            mid = _validate_id(doc["_id"])
            key = f"{name}/{mid}.md"
            if name == "memories" and key != doc["r2_key"]:
                raise BackupError("Unexpected memory object path")
            result[key] = doc
    return result


def _validate(rows, bodies):
    if set(rows) != {*_COLLECTIONS, "history", "memories"}:
        raise BackupError("Unknown snapshot collection")
    for docs in rows.values():
        if len({d["_id"] for d in docs}) != len(docs):
            raise BackupError("Duplicate record")
    users = rows["users"]
    if (any(not u.get("principal_id") or not u.get("disabled")
            or set(u) - {*_ACCOUNT_FIELDS, "disabled"} for u in users)
            or len({u["principal_id"] for u in users}) != len(users)):
        raise BackupError("Missing or duplicate account principal. Complete identity migration first")
    groups = {g["_id"] for g in rows["collaboration_groups"]}
    if (not groups <= {w["_id"] for w in rows["workspaces"]}
            or any(g["pending"] for g in rows["collaboration_groups"])
            or any(r["group"] not in groups or "preview" in r
                   or r.get("visibility") not in {"shared", "personal"}
                   for r in rows["collaboration_records"])):
        raise BackupError("Inconsistent protected workspace data")
    objects = _objects(rows)
    if set(objects) != set(bodies):
        raise BackupError("Incomplete Markdown set")
    for path, doc in objects.items():
        meta, body = schema.parse_markdown(bodies[path])
        if meta.get("id") != doc["_id"] or not body.strip():
            raise BackupError("Markdown identity or body mismatch")
        if path.startswith("memories/") and body.strip() != doc["content"].strip():
            raise BackupError("Mongo and R2 disagree. Reconcile the store first")


def export_bytes(store, passphrase):
    salt, nonce = os.urandom(16), os.urandom(12)
    cipher = _cipher(passphrase, salt)
    try:
        rows = _snapshot(store)
        bodies = {}
        size = 0
        for key in _objects(rows):
            bodies[key] = store._r2.get_md(key)
            size += len(bodies[key].encode())
            if size > MAX_ARCHIVE_BYTES:
                raise BackupError("Snapshot exceeds the size limit")
        _validate(rows, bodies)
        if _snapshot(store) != rows:
            raise BackupError("Data changed during snapshot. Stop writers and retry")
        data = BSON.encode({"created_at": datetime.now(timezone.utc), "rows": rows, "bodies": bodies})
    except (R2Error, PyMongoError, BSONError, StoreError, KeyError, ValueError, TypeError):
        raise BackupError("Snapshot incomplete. Check Mongo, R2 and record integrity") from None
    header = _MAGIC + salt + nonce
    if len(header) + len(data) + 16 > MAX_ARCHIVE_BYTES:
        raise BackupError("Snapshot exceeds the size limit")
    return header + cipher.encrypt(nonce, data, header)


def _decode(data, passphrase):
    offset = len(_MAGIC)
    if not data.startswith(_MAGIC) or not offset + 44 < len(data) <= MAX_ARCHIVE_BYTES:
        raise BackupError("Unsupported, truncated or oversized snapshot")
    cipher = _cipher(passphrase, data[offset:offset + 16])
    header = data[:offset + 28]
    try:
        payload = BSON(cipher.decrypt(header[-12:], data[len(header):], header)).decode()
        _validate(payload["rows"], payload["bodies"])
        return payload
    except (InvalidTag, BSONError, StoreError, KeyError, TypeError, AttributeError, ValueError):
        raise BackupError("Invalid snapshot or passphrase. No changes made") from None


def _stage(name):
    return "system_restore_stage_" + name


def _preflight(store, digest, rows, bodies):
    db = store._db
    journal = db[_JOURNAL].find_one({"_id": "restore"})
    if journal and journal["digest"] != digest:
        raise BackupError("Resume with the original archive")
    mapping = _collections(store)
    existing = set(db.list_collection_names())
    keys = set(store._r2.list_md(prefix=""))
    if not journal and (existing or keys):
        raise BackupError("Restore requires an empty isolated database and bucket")
    allowed = {c.name for c in mapping.values()} | {_stage(name) for name in mapping} | {_JOURNAL}
    if existing - allowed or keys - set(bodies):
        raise BackupError("Destination changed during recovery")
    objects = _objects(rows)
    for key in keys:
        if store._r2.get_md(key) != bodies[key]:
            raise BackupError("Existing destination object differs")
        if key.startswith("memories/"):
            head = store._r2.head(key)
            if not head or not head.get("etag"):
                raise BackupError("Missing destination ETag")
            objects[key].update(r2_etag=head["etag"], bytes=head["bytes"])
    for name, coll in mapping.items():
        stage = db[_stage(name)]
        if coll.name in existing and stage.name in existing:
            raise BackupError("Destination collection already exists")
        current = coll if coll.name in existing else stage
        expected = {d["_id"]: d for d in rows[name]}
        if current is coll and coll.count_documents({}) != len(expected):
            raise BackupError("Published collection differs")
        for doc in current.find():
            if doc != expected.get(doc["_id"]):
                raise BackupError("Destination record differs")
    return bool(journal), keys


def restore_bytes(store, data, passphrase, *, apply=False):
    """Validate all authenticated contents before performing any writes."""
    payload = _decode(data, passphrase)
    rows, bodies = payload["rows"], payload["bodies"]
    digest = hashlib.sha256(data).hexdigest()
    report = {"applied": False, "created_at": payload["created_at"].isoformat() + "Z",
              "objects": len(bodies), "counts": {k: len(v) for k, v in rows.items()}}
    try:
        resume, keys = _preflight(store, digest, rows, bodies)
        report["resuming"] = resume
        if not apply:
            return report
        journal = store._db[_JOURNAL]
        if not resume:
            journal.insert_one({"_id": "restore", "digest": digest})
        objects = _objects(rows)
        for key, body in bodies.items():
            if key not in keys:
                etag, size = store._r2.put_md(key, body, if_none_match="*")
                if key.startswith("memories/"):
                    objects[key].update(r2_etag=etag, bytes=size)
        mapping = _collections(store)
        published = set(store._db.list_collection_names())
        for name, coll in mapping.items():
            if coll.name in published:
                continue
            stage = store._db[_stage(name)]
            for doc in rows[name]:
                stage.update_one({"_id": doc["_id"]}, {"$setOnInsert": doc}, upsert=True)
                if stage.find_one({"_id": doc["_id"]}) != doc:
                    raise BackupError("Restored Mongo record verification failed")
        # Verify the whole staged set before publishing any documents. Never
        # replace a destination collection, even after a lost acknowledgement.
        active, verified = _preflight(store, digest, rows, bodies)
        if not active or verified != set(bodies):
            raise BackupError("Incomplete destination. Resume with the original archive")
        for name, coll in mapping.items():
            if rows[name] and coll.name not in published:
                stage = store._db[_stage(name)]
                if stage.count_documents({}) != len(rows[name]):
                    raise BackupError("Incomplete staging collection")
                stage.rename(coll.name, dropTarget=False)
        store.ensure_indexes()
        journal.delete_one({"_id": "restore", "digest": digest})
        report["applied"] = True
        return report
    except (R2Error, PyMongoError, StoreError):
        raise BackupError("Recovery interrupted. Keep the destination offline and retry the same archive") from None


def _password(creating=False):
    return os.environ.get("MEMORY_BACKUP_PASSPHRASE") or typer.prompt(
        "Backup passphrase", hide_input=True, confirmation_prompt=creating)


def register_cli(app, store_factory):
    @app.command("system-backup")
    def create(path: Path):
        """Encrypt an offline operator snapshot into a new private file."""
        try:
            data = export_bytes(store_factory(), _password(creating=True))
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
            except BaseException:
                path.unlink(missing_ok=True)
                raise
            typer.echo(f"Encrypted snapshot written ({len(data)} bytes)")
        except (OSError, BackupError) as exc:
            raise typer.BadParameter(str(exc)) from None

    @app.command("system-restore")
    def restore(path: Path, apply: bool = typer.Option(False, "--apply")):
        """Verify an isolated destination and snapshot. Pass --apply to restore."""
        try:
            with path.open("rb") as fh:
                data = fh.read(MAX_ARCHIVE_BYTES + 1)
            report = restore_bytes(store_factory(), data, _password(), apply=apply)
            typer.echo(json.dumps(report, indent=2))
            if apply:
                typer.echo("Users disabled. Verify revocations and reset credentials before enabling access.")
        except (OSError, BackupError) as exc:
            raise typer.BadParameter(str(exc)) from None
