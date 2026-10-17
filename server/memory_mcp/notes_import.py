"""Import Obsidian/Notion markdown and Netscape bookmarks into memory."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import schema
from .store import MemoryStore, StoreError

_A_TAG = re.compile(
    r'<a\s[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_STRIP = re.compile(r"<[^>]+>")


def parse_bookmarks_html(html: str) -> List[Dict[str, str]]:
    """Netscape bookmark file: one record per <A HREF>."""
    out: List[Dict[str, str]] = []
    for href, inner in _A_TAG.findall(html or ""):
        href = href.strip()
        if not href or href.lower().startswith("javascript:"):
            continue
        title = _TAG_STRIP.sub("", inner).strip() or href
        out.append({"title": title[:200], "url": href})
    return out


def _read_markdown_file(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = schema.parse_markdown(text) if text.lstrip().startswith("---") else ({}, text)
    content = (body or text or "").strip()
    title = (meta.get("title") or path.stem)[:200]
    if not content:
        content = title
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.replace(",", " ").split() if t.strip()]
    return {
        "title": title,
        "content": content,
        "type": meta.get("type") or schema.DEFAULT_TYPE,
        "tags": list(tags),
        "scope": meta.get("scope") or schema.DEFAULT_SCOPE,
        "source": str(path),
    }


def iter_markdown_paths(root: Path) -> List[Path]:
    skip = {".obsidian", ".git", "__MACOSX", "node_modules"}
    files: List[Path] = []
    if root.is_file() and root.suffix.lower() == ".md":
        return [root]
    for p in sorted(root.rglob("*.md")):
        if any(part in skip for part in p.parts):
            continue
        files.append(p)
    return files


def import_bookmarks_html(store: MemoryStore, html: str, *, source: str = "bookmarks") -> Dict[str, Any]:
    imported: List[str] = []
    errors: List[Dict[str, str]] = []
    for rec in parse_bookmarks_html(html):
        body = f"{rec['title']}\n\n{rec['url']}"
        try:
            doc = store.store(
                content=body,
                title=rec["title"],
                type="reference",
                tags=["bookmark"],
                source=source,
            )
            imported.append(doc["id"])
        except StoreError as exc:
            errors.append({"title": rec["title"], "error": str(exc)})
    return {"imported": imported, "count": len(imported), "errors": errors, "skipped": []}


def import_markdown_tree(store: MemoryStore, root: Path) -> Dict[str, Any]:
    imported: List[str] = []
    errors: List[Dict[str, str]] = []
    skipped: List[str] = []
    for path in iter_markdown_paths(root):
        rec = _read_markdown_file(path)
        try:
            doc = store.store(
                content=rec["content"],
                title=rec["title"],
                type=rec["type"] if schema.is_valid_type(rec["type"]) else schema.DEFAULT_TYPE,
                tags=rec["tags"] + ["imported"],
                scope=rec["scope"] if schema.is_valid_scope(rec["scope"]) else schema.DEFAULT_SCOPE,
                source=rec["source"],
            )
            imported.append(doc["id"])
        except StoreError as exc:
            skipped.append(str(path))
            errors.append({"path": str(path), "error": str(exc)})
    return {"imported": imported, "count": len(imported), "errors": errors, "skipped": skipped}


def import_notes(store: MemoryStore, path: Path) -> Dict[str, Any]:
    """Auto-detect bookmarks.html, .md file, directory of markdown, or zip."""
    p = path.expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(str(p))
    if p.is_file() and p.suffix.lower() in {".html", ".htm"}:
        return import_bookmarks_html(store, p.read_text(encoding="utf-8", errors="replace"), source=str(p))
    if p.is_file() and p.suffix.lower() == ".md":
        return import_markdown_tree(store, p)
    if p.is_file() and p.suffix.lower() == ".zip":
        import tempfile

        with zipfile.ZipFile(p) as z, tempfile.TemporaryDirectory() as tmp:
            z.extractall(tmp)
            return import_markdown_tree(store, Path(tmp))
    if p.is_dir():
        return import_markdown_tree(store, p)
    raise ValueError(f"unsupported import path: {p}")
