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

# ── Enums ────────────────────────────────────────────────────────────────
# Kept as plain tuples (not Enums) so they serialise trivially to Mongo / JSON.
MEMORY_TYPES = (
    "note",        # freeform capture
    "fact",        # a discrete piece of knowledge
    "decision",    # a choice + rationale
    "task",        # something to do
    "preference",  # a durable user/project preference
    "reference",   # a link / citation / pointer
    "code",        # a code snippet or pattern
    "conversation",# a chat excerpt / summary
)

SCOPES = ("global", "project", "agent", "user")

DEFAULT_TYPE = "note"
DEFAULT_SCOPE = "global"


def is_valid_type(value: str) -> bool:
    return value in MEMORY_TYPES


def is_valid_scope(value: str) -> bool:
    return value in SCOPES


# ── R2 key scheme ────────────────────────────────────────────────────────
R2_PREFIX = "memories"


def r2_key_for(memory_id: str) -> str:
    """Canonical R2 object key for a memory id."""
    return f"{R2_PREFIX}/{memory_id}.md"


# ── Frontmatter (the .md file in R2) ─────────────────────────────────────
# We hand-roll a minimal YAML frontmatter writer/reader to avoid a PyYAML
# dependency. Only flat scalars + lists of strings are written, which is all
# this schema needs.

FRONTMATTER_KEYS = (
    "id",
    "type",
    "tags",
    "scope",
    "project",
    "agent",
    "source",
    "created_at",
    "updated_at",
    "expires_at",
)


def render_markdown(meta: Dict[str, Any], body: str) -> str:
    """Render the canonical .md artifact: frontmatter + body.

    `meta` should contain the FRONTMATTER_KEYS; unknown keys are ignored.
    Datetimes are rendered as ISO-8601 UTC.
    """
    lines: List[str] = ["---"]
    for key in FRONTMATTER_KEYS:
        if key not in meta:
            continue
        val = meta[key]
        if val is None:
            lines.append(f"{key}: null")
        elif isinstance(val, list):
            joined = ", ".join(str(v) for v in val)
            lines.append(f"{key}: [{joined}]")
        elif isinstance(val, datetime):
            lines.append(f"{key}: {_iso(val)}")
        else:
            # Escape newlines in strings; quote if it looks like a number/null.
            s = str(val).replace("\n", " ")
            lines.append(f"{key}: {s}")
    lines.append("---")
    lines.append("")
    lines.append(body.rstrip() + "\n")
    return "\n".join(lines)


def parse_markdown(text: str) -> tuple[Dict[str, Any], str]:
    """Parse a .md artifact back into (meta, body).

    Inverse of `render_markdown`. Tolerant: missing/empty frontmatter returns
    an empty meta dict and the whole text as body.
    """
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
                meta[key] = _parse_scalar(raw)
    return meta, body


def _parse_scalar(raw: str) -> Any:
    if raw == "null":
        return None
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [s.strip() for s in inner.split(",")]
    return raw


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


# ── Mongo index document ─────────────────────────────────────────────────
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
) -> Dict[str, Any]:
    """Construct a Mongo index doc. Validates enums; normalises defaults."""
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
        "scope": scope,
        "project": project,
        "agent": agent,
        "source": source,
        "metadata": dict(metadata or {}),
        "r2_etag": r2_etag,
        "bytes": bytes_,
        "embedding": None,  # RESERVED for v2
        "created_at": created_at,
        "updated_at": updated_at,
        "expires_at": expires_at,
    }


# ── Index DDL ────────────────────────────────────────────────────────────
# Run by `setup_wizard` and lazily by the store on first use.

def index_definitions() -> List[Dict[str, Any]]:
    """Return a list of {name, keys, options} dicts for `ensure_indexes()`."""
    return [
        # Full-text search over content + tags.
        {
            "name": "text_content_tags",
            "keys": [("_", "text")],  # placeholder; see note in store.ensure_indexes
            "options": {
                "name": "text_content_tags",
                "weights": {"content": 3, "tags": 2, "title": 2},
            },
        },
        # Common filter combination: scope + project + type.
        {
            "name": "scope_project_type",
            "keys": [("scope", 1), ("project", 1), ("type", 1)],
            "options": {"name": "scope_project_type"},
        },
        # Tag filter.
        {
            "name": "tags",
            "keys": [("tags", 1)],
            "options": {"name": "tags"},
        },
        # Pointer back to R2 object.
        {
            "name": "r2_key_unique",
            "keys": [("r2_key", 1)],
            "options": {"name": "r2_key_unique", "unique": True},
        },
        # TTL: documents with expires_at are auto-deleted by Mongo.
        {
            "name": "expires_ttl",
            "keys": [("expires_at", 1)],
            "options": {"name": "expires_ttl", "expireAfterSeconds": 0},
        },
    ]


def public_view(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Project a Mongo doc into a JSON-safe, id-tagged dict for API/CLI output.

    Drops internal fields (_id stays as `id` string) and the (possibly large)
    `embedding`, and converts datetimes to ISO strings.
    """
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
    return out


def snippet(content: str, length: int = 160) -> str:
    """Truncate content to a single-line snippet."""
    flat = " ".join(content.split())
    return flat if len(flat) <= length else flat[: length - 1] + "…"
