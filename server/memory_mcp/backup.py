"""Export / import the whole memory store as a zip.

Archive layout::

    manifest.json        # version, exported_at, count
    index.json           # list of memory index docs (metadata)
    memories/<id>.md     # the R2 markdown (frontmatter + body) per memory

Used by `memory export` / `memory import` and the admin `/api/export` /
`/api/import` endpoints, and safe to cron for backups.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List

from . import schema
from .config import Config
from .store import MemoryStore, StoreError, encode_cursor

EXPORT_VERSION = 1
_PAGE = 500


def _all_docs(store: MemoryStore) -> List[Dict[str, Any]]:
    """Every memory index doc (active + archived), cursor-paginated."""
    docs: List[Dict[str, Any]] = []
    after = None
    while True:
        page = store.list(status="all", limit=_PAGE, after=after)
        if not page:
            break
        docs.extend(page)
        if len(page) < _PAGE:
            break
        after = encode_cursor(page[-1])
    return docs


def export_bytes(cfg: Config, store: MemoryStore | None = None) -> bytes:
    """Build a zip of every memory: index.json + manifest.json + memories/<id>.md."""
    store = store or MemoryStore(cfg)
    buf = io.BytesIO()
    docs: List[Dict[str, Any]] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for view in _all_docs(store):
            mid = view.get("id")
            if not mid:
                continue
            try:
                md = store.download(mid).get("markdown", "")
            except Exception:  # noqa: BLE001 — best-effort per memory
                md = ""
            z.writestr(f"memories/{mid}.md", md)
            docs.append(view)
        manifest = {
            "version": EXPORT_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "count": len(docs),
        }
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
        z.writestr("index.json", json.dumps(docs, indent=2, default=str))
    return buf.getvalue()


def import_bytes(
    cfg: Config, data: bytes, store: MemoryStore | None = None
) -> Dict[str, Any]:
    """Restore memories from an export zip. Skips ids that already exist."""
    store = store or MemoryStore(cfg)
    imported: List[str] = []
    skipped: List[str] = []
    errors: List[Dict[str, str]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        index: List[Dict[str, Any]] = []
        if "index.json" in names:
            try:
                index = json.loads(z.read("index.json"))
            except Exception:  # noqa: BLE001
                index = []
        if not index:
            for n in sorted(names):
                if n.startswith("memories/") and n.endswith(".md"):
                    index.append({"id": n[len("memories/") : -3]})

        for view in index:
            mid = (view or {}).get("id")
            if not mid:
                continue
            path = f"memories/{mid}.md"
            try:
                md = z.read(path).decode("utf-8") if path in names else ""
            except Exception:  # noqa: BLE001
                md = ""
            meta, body = schema.parse_markdown(md) if md else ({}, "")
            content = body.strip() or view.get("snippet") or view.get("title") or ""
            try:
                store.store(
                    content=content or "(empty)",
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
