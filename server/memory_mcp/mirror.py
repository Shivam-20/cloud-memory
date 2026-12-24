"""Git / folder markdown mirror of memories.

Each memory is one ``memories/<id>.md`` file (same layout as R2). Optional
``git add && git commit`` after export.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import schema
from .store import MemoryStore, StoreError, encode_cursor

_PAGE = 200


def export_dir(store: MemoryStore, dest: Path) -> Dict[str, Any]:
    dest = dest.expanduser().resolve()
    (dest / "memories").mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    after = None
    while True:
        page = store.list(status="all", limit=_PAGE, after=after)
        if not page:
            break
        for view in page:
            mid = view.get("id")
            if not mid:
                continue
            try:
                md = store.download(mid).get("markdown", "")
            except Exception:  # noqa: BLE001
                md = ""
            (dest / "memories" / f"{mid}.md").write_text(md, encoding="utf-8")
            written.append(mid)
        if len(page) < _PAGE:
            break
        after = encode_cursor(page[-1])
    (dest / "README.md").write_text(
        "# memory mirror\n\nMarkdown export of the memory store. "
        "Re-import with `memory mirror-import <this-dir>`.\n",
        encoding="utf-8",
    )
    return {"count": len(written), "dir": str(dest)}


def import_dir(store: MemoryStore, src: Path) -> Dict[str, Any]:
    src = src.expanduser().resolve()
    root = src / "memories" if (src / "memories").is_dir() else src
    imported: List[str] = []
    skipped: List[str] = []
    errors: List[Dict[str, str]] = []
    for path in sorted(root.glob("*.md")):
        mid = path.stem
        text = path.read_text(encoding="utf-8", errors="replace")
        meta, body = schema.parse_markdown(text) if text.lstrip().startswith("---") else ({}, text)
        content = (body or "").strip() or meta.get("title") or path.stem
        try:
            store.store(
                content=content,
                importance=meta.get("importance"),
                pinned=meta.get("pinned"),
                expires_at=meta.get("expires_at"),
                title=meta.get("title") or path.stem,
                type=meta.get("type") or schema.DEFAULT_TYPE,
                tags=meta.get("tags") or [],
                scope=meta.get("scope"),
                project=meta.get("project"),
                agent=meta.get("agent"),
                source=meta.get("source"),
                memory_id=mid if _looks_like_id(mid) else None,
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


def _looks_like_id(value: str) -> bool:
    v = (value or "").strip().lower()
    return 16 <= len(v) <= 32 and all(c in "0123456789abcdef" for c in v)


def git_commit(dest: Path, message: str = "memory mirror export") -> Optional[str]:
    dest = dest.expanduser().resolve()
    try:
        subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "--is-inside-work-tree"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    subprocess.run(["git", "-C", str(dest), "add", "memories", "README.md"], check=False)
    r = subprocess.run(
        ["git", "-C", str(dest), "commit", "-m", message],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return r.stdout.strip() or r.stderr.strip() or "nothing to commit"
    return "committed"
