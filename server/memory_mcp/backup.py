"""Export / import the whole memory store as a verified zip.

Archive layout::

    manifest.json        # version, exported_at, count, checksummed entries
    index.json           # list of memory index docs (metadata)
    memories/<id>.md     # the R2 markdown (frontmatter + body) per memory

Exports are all-or-nothing: every R2 object is downloaded before the archive
is written, and the manifest carries per-file byte size and SHA-256. Imports
validate the complete archive before touching the store. Legacy archives
(without checksums) require ``strict=False`` and report every substitution.

Used by `memory export` / `memory import` and the admin `/api/export` /
`/api/import` endpoints, and safe to cron for backups.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from . import schema
from .config import Config
from .store import MemoryStore, StoreError, encode_cursor, _validate_id
from .quality import _date, _key

EXPORT_VERSION = 2
_PAGE = 500

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_MEMBERS = 10_000
MAX_MEMBER_BYTES = 10 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 500 * 1024 * 1024

_REQUIRED_MEMBERS = {"manifest.json", "index.json"}


class BackupError(Exception):
    """An archive is incomplete, corrupt, oversized, or unsupported."""


def _all_docs(store: MemoryStore) -> List[Dict[str, Any]]:
    """Every memory index doc (active + archived), cursor-paginated."""
    docs: List[Dict[str, Any]] = []
    after = None
    while True:
        page = store.list(status="all", limit=_PAGE, after=after, include_archived_workspaces=True)
        if not page:
            break
        docs.extend(page)
        if len(page) < _PAGE:
            break
        after = encode_cursor(page[-1])
    return docs


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _archive_bytes(data: bytes | BinaryIO) -> bytes:
    if hasattr(data, "read"):
        try:
            data.seek(0)
        except (AttributeError, OSError):
            pass
        raw = data.read(MAX_ARCHIVE_BYTES + 1)
    else:
        raw = bytes(data)
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise BackupError(
            f"archive exceeds the {MAX_ARCHIVE_BYTES // (1024 * 1024)} MiB limit"
        )
    if not raw:
        raise BackupError("empty archive")
    return raw


def _open_zip(raw: bytes) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupError(f"invalid zip archive: {exc}") from exc
    infos = z.infolist()
    if len(infos) > MAX_MEMBERS:
        z.close()
        raise BackupError(f"archive has more than {MAX_MEMBERS:,} members")
    names = [info.filename for info in infos]
    if len(names) != len(set(names)):
        z.close()
        raise BackupError("archive contains duplicate member names")
    return z


def _read_member(
    z: zipfile.ZipFile, name: str, *, total_so_far: int
) -> Tuple[bytes, int]:
    try:
        info = z.getinfo(name)
    except KeyError as exc:
        raise BackupError(f"missing archive member: {name}") from exc
    if info.file_size > MAX_MEMBER_BYTES:
        raise BackupError(f"member {name} exceeds the per-member size limit")
    with z.open(name) as fh:
        data = fh.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise BackupError(f"member {name} exceeds the per-member size limit")
    total = total_so_far + len(data)
    if total > MAX_TOTAL_UNCOMPRESSED_BYTES:
        raise BackupError("archive exceeds the total uncompressed size limit")
    return data, total


def _json_member(z: zipfile.ZipFile, name: str, total_so_far: int) -> Tuple[Any, int]:
    raw, total = _read_member(z, name, total_so_far=total_so_far)
    try:
        return json.loads(raw.decode("utf-8")), total
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError(f"{name} is not valid UTF-8 JSON: {exc}") from exc


def _quality_rows(store, docs):
    """Attach records to their source only. Exclude deleted bodies and review excerpts."""
    by_id = {d["id"]: d for d in docs}
    ids = list(by_id)
    for coll, name, field in (
        (store._history, "history", "memory_id"),
        (store._db.quality_events, "events", "memory_id"),
        (store._db.quality_edges, "edges", "source"),
    ):
        for item in coll.find({field: {"$in": ids}}, {"_id": 0}):
            by_id[item[field]].setdefault("quality", {}).setdefault(name, []).append(item)
    for review in store._db.quality_reviews.find({"sources.id": {"$in": ids}}):
        sources = review.get("sources") or []
        if len(sources) == 2 and all(r["id"] in by_id for r in sources):
            by_id[sources[0]["id"]].setdefault("quality", {}).setdefault("reviews", []).append(review)
    keys = {_key([{"_id": d["id"], "version": d["version"]}]): d for d in docs}
    for dismissal in store._db.quality_dismissals.find({"_id": {"$in": list(keys)}}):
        keys[dismissal["_id"]].setdefault("quality", {})["dismissals"] = [dismissal]


def _prepare_restore(view):
    """Validate attachments and decode Mongo timestamps before the first write."""
    mid = _validate_id(view["id"])
    fields = {key: view[key] for key in ("version", "related_ids") if key in view}
    if type(fields.get("version", 1)) is not int or fields.get("version", 1) < 1:
        raise ValueError("Invalid version")
    for link in fields.get("related_ids") or []:
        _validate_id(link)
    for key in ("created_at", "updated_at", "archived_at"):
        if view.get(key):
            fields[key] = _date(view[key])
    quality = view.get("quality", {})
    for kind, records in quality.items():
        if kind not in ("history", "edges", "events", "reviews", "dismissals") or not isinstance(records, list):
            raise ValueError("Invalid quality attachment")
        for item in records:
            if kind in ("history", "events") and item["memory_id"] != mid:
                raise ValueError("Wrong history source")
            if kind == "edges":
                if item["source"] != mid or _validate_id(item["target"]) == mid:
                    raise ValueError("Invalid replacement")
                _date(item["effective_at"])
            if kind in ("reviews", "dismissals") and not isinstance(item["_id"], str):
                raise ValueError("Invalid review key")
            for key in ("created_at", "updated_at", "saved_at", "expires_at", "effective_at",
                        "reversed_at", "reviewed_at", "at"):
                if item.get(key) is not None:
                    item[key] = _date(item[key])
    return fields


def _restore_quality(store, view, fields):
    quality = view.get("quality", {})
    for name, coll in (("edges", store._db.quality_edges), ("history", store._history),
                       ("events", store._db.quality_events), ("reviews", store._db.quality_reviews),
                       ("dismissals", store._db.quality_dismissals)):
        for row in quality.get(name, []):
            coll.insert_one(row)
    if quality:
        # Keep partial imports archived until all replacement filters are in place.
        store._coll.update_one({"_id": view["id"]}, {"$set": {"archived_at": fields.get("archived_at")}})


def export_bytes(cfg: Config, store: MemoryStore | None = None) -> bytes:
    """Build a checksummed zip of every memory, or fail without an archive."""
    store = store or MemoryStore(cfg)
    docs: List[Dict[str, Any]] = []
    members: List[Tuple[str, bytes]] = []
    entries: List[Dict[str, Any]] = []
    for view in _all_docs(store):
        mid = view.get("id")
        if not mid:
            raise BackupError("index contains a memory without an id")
        try:
            markdown = store.download(str(mid)).get("markdown")
        except Exception as exc:  # noqa: BLE001 — all-or-nothing export
            raise BackupError(f"failed to read memory {mid}: {exc}") from exc
        if not isinstance(markdown, str):
            raise BackupError(f"memory {mid} has no Markdown content")
        body = markdown.encode("utf-8")
        path = f"memories/{mid}.md"
        members.append((path, body))
        entries.append(
            {"id": str(mid), "path": path, "bytes": len(body), "sha256": _sha256(body)}
        )
        docs.append(view)

    _quality_rows(store, docs)
    index_bytes = json.dumps(docs, indent=2, default=str).encode()
    if len(index_bytes) > MAX_MEMBER_BYTES:
        raise BackupError("Index and history exceed the per-member size limit")
    manifest = {
        "version": EXPORT_VERSION,
        "index_sha256": _sha256(index_bytes),
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "count": len(docs),
        "entries": entries,
    }
    buf = io.BytesIO()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for path, body in members:
                z.writestr(path, body)
            z.writestr("index.json", index_bytes)
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
    except Exception as exc:  # noqa: BLE001 — never emit a partial backup
        raise BackupError(f"failed to write archive: {exc}") from exc
    return buf.getvalue()


def _strict_members(z: zipfile.ZipFile) -> Tuple[List[Dict[str, Any]], Dict[str, bytes]]:
    """Validate a current-format archive completely before any store writes."""
    names = set(z.namelist())
    missing = _REQUIRED_MEMBERS - names
    if missing:
        raise BackupError(f"archive is missing required members: {sorted(missing)}")

    manifest, total = _json_member(z, "manifest.json", 0)
    index, total = _json_member(z, "index.json", total)
    if not isinstance(manifest, dict):
        raise BackupError("manifest.json must be an object")
    if "index_sha256" in manifest and _sha256(z.read("index.json")) != manifest["index_sha256"]:
        raise BackupError("index.json checksum mismatch")
    if manifest.get("version") != EXPORT_VERSION:
        raise BackupError("legacy or unsupported archive; import with strict=False")
    if not isinstance(index, list):
        raise BackupError("index.json must be a list")
    count = manifest.get("count")
    entries = manifest.get("entries")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise BackupError("manifest count is invalid")
    if not isinstance(entries, list) or len(entries) != count:
        raise BackupError("manifest entry count does not match its count field")
    if len(index) != count:
        raise BackupError("index.json count does not match the manifest")

    index_ids: List[str] = []
    for view in index:
        mid = view.get("id") if isinstance(view, dict) else None
        if not isinstance(mid, str) or not mid:
            raise BackupError("index.json contains a memory without an id")
        index_ids.append(mid)

    members: Dict[str, bytes] = {}
    expected: set[str] = set(_REQUIRED_MEMBERS)
    for entry in entries:
        if not isinstance(entry, dict):
            raise BackupError("manifest entry must be an object")
        mid = entry.get("id")
        path = entry.get("path")
        size = entry.get("bytes")
        digest = entry.get("sha256")
        if not isinstance(mid, str) or not mid:
            raise BackupError("manifest entry has an invalid id")
        if path != f"memories/{mid}.md":
            raise BackupError(f"manifest path does not match memory {mid}")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise BackupError(f"manifest size is invalid for memory {mid}")
        if size > MAX_MEMBER_BYTES:
            raise BackupError(f"memory {mid} exceeds the per-member size limit")
        if not isinstance(digest, str) or len(digest) != 64:
            raise BackupError(f"manifest checksum is invalid for memory {mid}")
        try:
            int(digest, 16)
        except ValueError as exc:
            raise BackupError(f"manifest checksum is invalid for memory {mid}") from exc
        if path not in names:
            raise BackupError(f"archive is missing memory member: {path}")
        data, total = _read_member(z, path, total_so_far=total)
        if len(data) != size:
            raise BackupError(f"size mismatch for memory {mid}")
        if _sha256(data) != digest.lower():
            raise BackupError(f"checksum mismatch for memory {mid}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BackupError(f"memory {mid} is not valid UTF-8") from exc
        if not schema.parse_markdown(text)[1].strip():
            raise BackupError(f"memory {mid} has empty content")
        members[mid] = data
        expected.add(path)

    if set(members) != set(index_ids):
        raise BackupError("manifest entries do not match index.json")
    if names != expected:
        extra = sorted(names - expected)
        absent = sorted(expected - names)
        raise BackupError(
            f"archive members do not match the manifest (extra={extra}, missing={absent})"
        )
    return index, members


def _non_strict_members(
    z: zipfile.ZipFile,
) -> Tuple[List[Dict[str, Any]], Dict[str, Optional[bytes]], List[Dict[str, str]]]:
    """Best-effort validation for legacy or partially substituted archives."""
    errors: List[Dict[str, str]] = []
    names = set(z.namelist())
    total = 0
    manifest: Optional[Dict[str, Any]] = None
    index: List[Dict[str, Any]] = []
    if "manifest.json" in names:
        try:
            raw_manifest, total = _json_member(z, "manifest.json", total)
            if isinstance(raw_manifest, dict):
                manifest = raw_manifest
            else:
                errors.append({"id": "*", "error": "manifest.json is not an object"})
        except BackupError as exc:
            errors.append({"id": "*", "error": str(exc)})
    if "index.json" in names:
        try:
            raw_index, total = _json_member(z, "index.json", total)
            if isinstance(raw_index, list):
                index = [row for row in raw_index if isinstance(row, dict)]
            else:
                errors.append({"id": "*", "error": "index.json is not a list"})
        except BackupError as exc:
            errors.append({"id": "*", "error": str(exc)})
    if not index:
        index = [
            {"id": name[len("memories/") : -3]}
            for name in sorted(names)
            if name.startswith("memories/") and name.endswith(".md")
        ]
        errors.append({"id": "*", "error": "index.json unusable; derived from members"})

    entries: Dict[str, Dict[str, Any]] = {}
    if manifest and isinstance(manifest.get("entries"), list):
        for entry in manifest["entries"]:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                entries[entry["id"]] = entry
    if manifest and isinstance(manifest.get("count"), int):
        if manifest["count"] != len(index):
            errors.append({"id": "*", "error": "manifest count does not match index.json"})

    members: Dict[str, Optional[bytes]] = {}
    for view in index:
        mid = view.get("id")
        if not isinstance(mid, str) or not mid:
            errors.append({"id": "*", "error": "index entry without an id"})
            continue
        path = f"memories/{mid}.md"
        if path not in names:
            members[mid] = None
            errors.append({"id": mid, "error": f"missing member {path}; used fallback"})
            continue
        data, total = _read_member(z, path, total_so_far=total)
        entry = entries.get(mid)
        if entry is not None:
            digest = entry.get("sha256")
            size = entry.get("bytes")
            if isinstance(size, int) and not isinstance(size, bool) and len(data) != size:
                raise BackupError(f"size mismatch for memory {mid}")
            if isinstance(digest, str) and _sha256(data) != digest.lower():
                raise BackupError(f"checksum mismatch for memory {mid}")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            members[mid] = None
            errors.append({"id": mid, "error": "member is not valid UTF-8; used fallback"})
            continue
        members[mid] = data
    return index, members, errors


def import_bytes(
    cfg: Config,
    data: bytes | BinaryIO,
    store: MemoryStore | None = None,
    *,
    strict: bool = True,
) -> Dict[str, Any]:
    """Restore memories from an export zip. Skips ids that already exist.

    ``strict=True`` validates every member, size, and checksum before writing
    anything. ``strict=False`` accepts legacy archives and records each
    substitution in ``errors`` instead of applying it silently.
    """
    store = store or MemoryStore(cfg)
    raw = _archive_bytes(data)
    z = _open_zip(raw)
    try:
        if strict:
            index, members = _strict_members(z)
            prior_errors: List[Dict[str, str]] = []
        else:
            index, members, prior_errors = _non_strict_members(z)
    finally:
        z.close()

    try:
        prepared = {v["id"]: _prepare_restore(v) for v in index if v.get("id")}
    except (ValueError, StoreError, KeyError, TypeError, AttributeError) as exc:
        raise BackupError("Invalid restore metadata") from exc
    imported: List[str] = []
    skipped: List[str] = []
    errors: List[Dict[str, str]] = list(prior_errors)
    for view in index:
        mid = view.get("id")
        if not isinstance(mid, str) or not mid:
            continue
        blob = members.get(mid)
        if blob is None:
            md = ""
        else:
            md = blob.decode("utf-8")
        meta, body = schema.parse_markdown(md) if md else ({}, "")
        content = body.strip()
        if not content:
            if strict:
                raise BackupError(f"memory {mid} has empty content")
            content = view.get("snippet") or view.get("title") or "(empty)"
            errors.append({"id": mid, "error": "empty content; used index fallback"})
        try:
            fields = prepared[mid]
            staged = {**fields, "archived_at": datetime.now(timezone.utc)} if view.get("quality") else fields
            store.store(
                content=content,
                metadata=view.get("metadata"),
                _restore_fields=staged,
                importance=view.get("importance"),
                pinned=view.get("pinned"),
                expires_at=view.get("expires_at"),
                title=view.get("title") or meta.get("title"),
                type=view.get("type") or meta.get("type") or schema.DEFAULT_TYPE,
                tags=view.get("tags") or meta.get("tags") or [],
                scope=view.get("scope") or meta.get("scope"),
                project=view.get("project") or meta.get("project"),
                agent=view.get("agent") or meta.get("agent"),
                source=view.get("source") or meta.get("source"),
                memory_id=mid,
                owner=view.get("owner") or meta.get("owner"),
            )
            _restore_quality(store, view, fields)
            imported.append(mid)
        except StoreError:
            skipped.append(mid)
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": mid, "error": str(exc)})
    return {
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
        "count": len(imported),
    }
