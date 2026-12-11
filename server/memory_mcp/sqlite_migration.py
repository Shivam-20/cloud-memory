"""One-shot import of the legacy SQLite stores into Mongo.

``tokens.db`` (``api_tokens``, ``token_usage``, ``webhooks``) and ``oauth.db``
(``oauth_clients``, ``oauth_codes``, ``oauth_tokens``, ``oauth_consents``) are
copied table by table. A table is imported only while its target collection is
empty, so a stale copy of a file on a second machine never resurrects tokens
that were deleted after the first migration. Once a file has been processed it
is renamed ``<name>.migrated-to-mongo`` (rename it back to re-run).

``creds.db`` is never migrated: it holds the Mongo URI itself.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pymongo.errors import DuplicateKeyError

from .config import config_dir

log = logging.getLogger(__name__)

TOKENS_DB_NAME = "tokens.db"
OAUTH_DB_NAME = "oauth.db"
MIGRATED_SUFFIX = ".migrated-to-mongo"

# TTL indexes delete OAuth rows this long after they expire, so refresh-token
# reuse detection and recent audit lookups still see them for a while.
CODE_TTL_GRACE_SEC = 60 * 60 * 24
TOKEN_TTL_GRACE_SEC = 60 * 60 * 24 * 7

Converter = Callable[[Dict[str, Any]], Dict[str, Any]]


def tokens_db_path() -> Path:
    return config_dir() / TOKENS_DB_NAME


def oauth_db_path() -> Path:
    return config_dir() / OAUTH_DB_NAME


def ttl_date(expires_at: int, grace_sec: int) -> datetime:
    return datetime.fromtimestamp(int(expires_at) + int(grace_sec), tz=timezone.utc)


def _list(value: Any) -> List[str]:
    if isinstance(value, list):
        items = value
    else:
        try:
            items = json.loads(value) if value else []
        except (TypeError, ValueError):
            return []
    if not isinstance(items, list):
        return []
    return [str(item) for item in items if isinstance(item, str) and item.strip()]


def _opt_int(value: Any) -> Optional[int]:
    return None if value is None else int(value)


# ── row converters ───────────────────────────────────────────────────────
def _token_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "_id": row["id"],
        "name": row.get("name") or "",
        "token_hash": row.get("token_hash") or "",
        "token_prefix": row.get("token_prefix") or "",
        "scopes": _list(row.get("scopes")),
        "expires_at": _opt_int(row.get("expires_at")),
        "created_at": int(row.get("created_at") or 0),
        "revoked_at": _opt_int(row.get("revoked_at")),
        "last_used_at": _opt_int(row.get("last_used_at")),
        "last_used_ip": row.get("last_used_ip"),
        "allowed_ips": _list(row.get("allowed_ips")),
        "created_by": row.get("created_by") or "",
        "for_user": row.get("for_user") or "",
        # Rows from before memory_access existed were all-access.
        "memory_access": row.get("memory_access") or "all",
        "allowed_projects": _list(row.get("allowed_projects")),
        "allowed_tags": _list(row.get("allowed_tags")),
        "allowed_memory_scopes": _list(row.get("allowed_memory_scopes")),
        "scope_acl": int(row.get("scope_acl") or 0),
    }


def _usage_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "_id": f"{row['token_id']}:{row['day']}",
        "token_id": row["token_id"],
        "day": row["day"],
        "requests": int(row.get("requests") or 0),
    }


def _webhook_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    created = int(row.get("created_at") or 0)
    return {
        "_id": row["id"],
        "url": row.get("url") or "",
        "events": _list(row.get("events")),
        "enabled": bool(row.get("enabled", 1)),
        "created_at": created,
        "secret": row.get("secret") or None,
        "seq": created * 1_000_000 + int(row.get("rowid") or 0),
    }


def _client_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "_id": row["client_id"],
        "name": row.get("name") or "",
        "redirect_uris": _list(row.get("redirect_uris")),
        "scopes": _list(row.get("scopes")),
        "created_at": int(row.get("created_at") or 0),
        "revoked_at": _opt_int(row.get("revoked_at")),
    }


def _grants(row: Dict[str, Any]) -> Dict[str, Any]:
    projects = _list(row.get("allowed_projects"))
    workspace_access = row.get("workspace_access")
    if workspace_access not in {"all", "selected"}:
        workspace_access = "selected" if projects else "all"
    workspaces = _list(row.get("allowed_workspaces")) or projects
    if workspace_access == "all":
        workspaces = []
    return {
        "source_token_id": row.get("source_token_id"),
        "memory_access": row.get("memory_access") or "all",
        "allowed_projects": workspaces,
        "allowed_tags": _list(row.get("allowed_tags")),
        "allowed_tag_slugs": _list(row.get("allowed_tag_slugs")),
        "allowed_memory_scopes": _list(row.get("allowed_memory_scopes")),
        "workspace_access": workspace_access,
        "allowed_workspaces": workspaces,
        "scope_acl": bool(row.get("scope_acl", False)),
    }


def _code_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    expires = int(row["expires_at"])
    return {
        "_id": row["code_hash"],
        "client_id": row["client_id"],
        "subject": row["subject"],
        "scopes": _list(row.get("scopes")),
        "resource": row.get("resource") or "",
        "redirect_uri": row.get("redirect_uri") or "",
        "challenge": row.get("challenge") or "",
        "expires_at": expires,
        "expires_dt": ttl_date(expires, CODE_TTL_GRACE_SEC),
        "used_at": _opt_int(row.get("used_at")),
        **_grants(row),
    }


def _oauth_token_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    expires = int(row["expires_at"])
    return {
        "_id": row["token_hash"],
        "family_id": row["family_id"],
        "kind": row["kind"],
        "subject": row["subject"],
        "client_id": row["client_id"],
        "scopes": _list(row.get("scopes")),
        "resource": row.get("resource") or "",
        "expires_at": expires,
        "expires_dt": ttl_date(expires, TOKEN_TTL_GRACE_SEC),
        "revoked_at": _opt_int(row.get("revoked_at")),
        "created_at": int(row.get("created_at") or 0),
        "last_used_at": _opt_int(row.get("last_used_at")),
        **_grants(row),
    }


def consent_id(subject: str, client_id: str) -> str:
    return f"{subject}:{client_id}"


def _consent_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "_id": consent_id(row["subject"], row["client_id"]),
        "subject": row["subject"],
        "client_id": row["client_id"],
        "scopes": _list(row.get("scopes")),
        "updated_at": int(row.get("updated_at") or 0),
    }


TOKENS_TABLES: List[Tuple[str, str, Converter]] = [
    ("api_tokens", "api_tokens", _token_doc),
    ("token_usage", "token_usage", _usage_doc),
    ("webhooks", "webhooks", _webhook_doc),
]

OAUTH_TABLES: List[Tuple[str, str, Converter]] = [
    ("oauth_clients", "oauth_clients", _client_doc),
    ("oauth_codes", "oauth_codes", _code_doc),
    ("oauth_tokens", "oauth_tokens", _oauth_token_doc),
    ("oauth_consents", "oauth_consents", _consent_doc),
]


# ── driver ───────────────────────────────────────────────────────────────
def _read_rows(conn: sqlite3.Connection, table: str) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(f"SELECT rowid, * FROM {table}").fetchall()  # noqa: S608 - fixed names
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def migrate_file(
    db: Any,
    path: Path,
    tables: List[Tuple[str, str, Converter]],
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Import ``tables`` from the SQLite file at ``path`` into ``db``.

    Returns a report: ``{"path", "present", "tables": {name: {...}}, "renamed_to"}``.
    """
    report: Dict[str, Any] = {"path": str(path), "present": path.is_file(), "tables": {}, "renamed_to": None}
    if not report["present"]:
        return report
    try:
        # Not read-only: tokens.db may be in WAL mode, which needs the -shm file.
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        report["error"] = str(exc)
        return report
    with closing(conn):
        for table, collection, convert in tables:
            rows = _read_rows(conn, table)
            coll = db[collection]
            existing = coll.count_documents({})
            entry: Dict[str, Any] = {"rows": len(rows), "imported": 0, "existing": existing}
            report["tables"][table] = entry
            if existing:
                entry["skipped"] = "collection not empty"
                continue
            if dry_run:
                entry["would_import"] = len(rows)
                continue
            for row in rows:
                try:
                    coll.insert_one(convert(row))
                    entry["imported"] += 1
                except DuplicateKeyError:
                    continue
                except (KeyError, TypeError, ValueError):
                    log.warning("sqlite migration: skipped a malformed %s row", table)
    if dry_run:
        return report
    dest = path.with_name(path.name + MIGRATED_SUFFIX)
    try:
        path.replace(dest)
        report["renamed_to"] = str(dest)
    except OSError:
        log.warning("sqlite migration: imported %s but could not rename it", path)
    log.info(
        "sqlite migration: %s → %s",
        path,
        {t: e.get("imported", 0) for t, e in report["tables"].items()},
    )
    return report


def migrate_tokens_db(db: Any, *, dry_run: bool = False) -> Dict[str, Any]:
    return migrate_file(db, tokens_db_path(), TOKENS_TABLES, dry_run=dry_run)


def migrate_oauth_db(db: Any, *, dry_run: bool = False) -> Dict[str, Any]:
    return migrate_file(db, oauth_db_path(), OAUTH_TABLES, dry_run=dry_run)
