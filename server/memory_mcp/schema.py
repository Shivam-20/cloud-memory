"""Memory document schema, index definitions, and R2 key / frontmatter handling.

This module is the single source of truth for the memory *shape*:
  - the Mongo index doc fields
  - the .md frontmatter that mirrors them
  - the MongoDB indexes (text + compound + TTL)
  - the type/scope enums

Both `store.py` and `setup_wizard.py` import from here, so the schema is
defined once and reused everywhere.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

MEMORY_TYPES = (
    "note",
    "fact",
    "decision",
    "task",
    "preference",
    "reference",
    "code",
    "conversation",
)

SCOPES = ("global", "project", "agent", "user")

DEFAULT_TYPE = "note"
DEFAULT_SCOPE = "global"


def is_valid_type(value: str) -> bool:
    return value in MEMORY_TYPES


def is_valid_scope(value: str) -> bool:
    return value in SCOPES


R2_PREFIX = "memories"


def r2_key_for(memory_id: str) -> str:
    return f"{R2_PREFIX}/{memory_id}.md"


FRONTMATTER_KEYS = (
    "id",
    "title",
    "type",
    "tags",
    "scope",
    "project",
    "agent",
    "source",
    "owner",
    "related_ids",
    "created_at",
    "updated_at",
    "expires_at",
    "importance",
    "pinned",
)


def _needs_quotes(s: str) -> bool:
    if not s:
        return True
    if s.strip() != s:
        return True
    if s.lower() in {"null", "true", "false", "yes", "no"}:
        return True
    return any(ch in s for ch in ":#[]{},'\"\\\n")


def _quote(s: str) -> str:
    escaped = (
        str(s)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", " ")
    )
    return f'"{escaped}"'


def _fmt_scalar(val: Any) -> str:
    s = str(val)
    return _quote(s) if _needs_quotes(s) else s


def render_markdown(meta: Dict[str, Any], body: str) -> str:
    lines: List[str] = ["---"]
    for key in FRONTMATTER_KEYS:
        if key not in meta:
            continue
        val = meta[key]
        if val is None:
            lines.append(f"{key}: null")
        elif isinstance(val, bool):
            lines.append(f"{key}: {str(val).lower()}")
        elif isinstance(val, list):
            joined = ", ".join(_fmt_scalar(v) for v in val)
            lines.append(f"{key}: [{joined}]")
        elif isinstance(val, datetime):
            lines.append(f"{key}: {_iso(val)}")
        else:
            s = str(val).replace("\n", " ")
            lines.append(f"{key}: {_fmt_scalar(s)}")
    lines.append("---")
    lines.append("")
    lines.append(body.rstrip() + "\n")
    return "\n".join(lines)


def parse_markdown(text: str) -> tuple[Dict[str, Any], str]:
    meta: Dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            fm_block = parts[1].strip()
            body = parts[2].lstrip("\n")
            for line in fm_block.splitlines():
                line = line.strip()
                if not line or ":" not in line:
                    continue
                key, _, raw = line.partition(":")
                key = key.strip()
                raw = raw.strip()
                meta[key] = (raw == "true" if key == "pinned" and raw in ("true", "false")
                             else _parse_scalar(raw))
    return meta, body


def _parse_scalar(raw: str) -> Any:
    if raw == "null":
        return None
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return _parse_list(inner)
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        return _unquote(raw[1:-1])
    return raw


def _parse_list(inner: str) -> List[str]:
    items: List[str] = []
    buf: List[str] = []
    in_quotes = False
    escape = False
    for ch in inner:
        if escape:
            buf.append(ch)
            escape = False
            continue
        if ch == "\\" and in_quotes:
            escape = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            continue
        if ch == "," and not in_quotes:
            items.append(_parse_list_item("".join(buf)))
            buf = []
            continue
        buf.append(ch)
    if buf:
        items.append(_parse_list_item("".join(buf)))
    return items


def _parse_list_item(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return _unquote(s[1:-1])
    return s


def _unquote(s: str) -> str:
    return s.replace('\\"', '"').replace("\\\\", "\\")


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def build_index_doc(
    *,
    memory_id: str,
    content: str,
    title: Optional[str],
    type_: str,
    tags: List[str],
    scope: str,
    project: Optional[str],
    agent: Optional[str],
    source: Optional[str],
    metadata: Dict[str, Any],
    r2_etag: Optional[str],
    bytes_: Optional[int],
    created_at: datetime,
    updated_at: datetime,
    expires_at: Optional[datetime],
    owner: Optional[str] = None,
    archived_at: Optional[datetime] = None,
    related_ids: Optional[List[str]] = None,
    workspace_slug: Optional[str] = None,
    tag_slugs: Optional[List[str]] = None,
    organization_schema_version: int = 0,
) -> Dict[str, Any]:
    if not is_valid_type(type_):
        type_ = DEFAULT_TYPE
    if not is_valid_scope(scope):
        scope = DEFAULT_SCOPE
    return {
        "_id": memory_id,
        "r2_key": r2_key_for(memory_id),
        "content": content,
        "title": title,
        "type": type_,
        "tags": list(tags or []),
        # Canonical organization fields are additive Mongo-only index data.
        # Version 0 means not yet normalized by migrate-organization.
        "workspace_slug": workspace_slug,
        "tag_slugs": list(tag_slugs or []),
        "organization_schema_version": int(organization_schema_version),
        "scope": scope,
        "project": project,
        "agent": agent,
        "source": source,
        "owner": owner,
        "related_ids": list(related_ids or []),
        "metadata": dict(metadata or {}),
        "r2_etag": r2_etag,
        "bytes": bytes_,
        "embedding": None,
        "version": 1,
        "created_at": created_at,
        "updated_at": updated_at,
        "expires_at": expires_at,
        "archived_at": archived_at,
    }


def public_view(doc: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in doc.items():
        if k == "embedding":
            continue
        if k == "_id":
            out["id"] = str(v)
        elif isinstance(v, datetime):
            out[k] = _iso(v)
        elif k == "metadata" and isinstance(v, dict):
            out[k] = dict(v)
        else:
            out[k] = v
    if "r2_key" in doc:
        out.setdefault("importance", "normal")
        out.setdefault("pinned", False)
    if out.get("version") is None:
        out["version"] = 1
    return out


def snippet(content: str, length: int = 160) -> str:
    flat = " ".join(content.split())
    return flat if len(flat) <= length else flat[: length - 1] + "…"
