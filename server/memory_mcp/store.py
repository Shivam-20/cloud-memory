"""Core memory store: MongoDB Atlas index + Cloudflare R2 content.

This is the single place where Mongo and R2 are coordinated. The MCP
server and the CLI both go through `MemoryStore`, so the consistency
rules are defined once:

    store/update:  write R2 FIRST, then Mongo index.
                   → if R2 fails, nothing is indexed (no orphan index).
                   → if Mongo fails after R2, an orphan .md may exist; a
                     best-effort cleanup attempt removes it.

    delete:        delete Mongo FIRST, then R2.
                   → if Mongo fails, nothing is deleted (content is safe).
                   → if R2 fails after Mongo, an orphan .md may remain;
                     cleanup is best-effort and never raises.

All public methods return plain dicts (via schema.public_view) so they're
JSON-safe for both the MCP server and the typer CLI.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pymongo
from pymongo import ASCENDING, TEXT, MongoClient
from pymongo.errors import (
    ConfigurationError,
    DuplicateKeyError,
    OperationFailure,
)

from . import organization, schema
from .access import AccessDenied, MemoryAccessContext, can_access
from .config import Config
from .embeddings import cosine, get_embedder
from .r2 import R2Client, R2Conflict, R2Error

log = logging.getLogger(__name__)

# Per-process guard: ensure_indexes() is idempotent at the DB level but still
# costs a round-trip on every new MemoryStore instance without this.
_INDEXES_ENSURED: set[tuple[str, str]] = set()

# Workers AI context is far smaller than stored skill dumps (multi-MB).
_EMBED_MAX_CHARS = 8000

# Fail fast on unreachable MongoDB (matches audit store; avoids 30s default hang).
MONGO_TIMEOUT_MS = 3000
MONGO_CLIENT_KWARGS = {
    "serverSelectionTimeoutMS": MONGO_TIMEOUT_MS,
    "connectTimeoutMS": MONGO_TIMEOUT_MS,
}


class StoreError(Exception):
    """Raised for store-level failures (DB unreachable, etc.)."""


class NotFound(Exception):
    """Raised when a memory id does not exist."""


class Conflict(StoreError):
    """Raised when a conditional update (version / ETag) does not match."""


def _priority(importance: str, pinned: bool) -> dict:
    if importance not in ("normal", "important", "critical"):
        raise StoreError("importance must be normal, important or critical")
    if not isinstance(pinned, bool):
        raise StoreError("pinned must be a boolean")
    return {"importance": importance, "pinned": pinned}


def _expiry(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise StoreError("expires_at must be an ISO timestamp") from exc
        if value.tzinfo is None:
            raise StoreError("expires_at requires a timezone")
    if value is not None and not isinstance(value, datetime):
        raise StoreError("expires_at must be a datetime")
    return value


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _date(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("Expected an ISO date or timestamp")
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _doc_version(doc: Dict[str, Any]) -> int:
    raw = doc.get("version")
    try:
        return int(raw) if raw is not None else 1
    except (TypeError, ValueError):
        return 1


def _new_id() -> str:
    # Short, URL-safe, sortable-ish. Use uuid4 hex for uniqueness.
    return uuid.uuid4().hex


_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REGEX_QUERY_MAX = 200


def _validate_id(memory_id: str) -> str:
    mid = (memory_id or "").strip()
    if not _ID_RE.fullmatch(mid):
        raise StoreError(
            "memory_id must match ^[A-Za-z0-9_-]{1,64}$"
        )
    return mid


def _safe_regex(query: str) -> Optional[Dict[str, Any]]:
    """Build a case-insensitive regex filter safe against regex metachars."""
    q = (query or "").strip()
    if not q:
        return None
    if len(q) > _REGEX_QUERY_MAX:
        q = q[:_REGEX_QUERY_MAX]
    return {"$regex": re.escape(q), "$options": "i"}


class MongoDiagnosis:
    """Structured result of diagnose_mongo()."""

    def __init__(self, status: str, hint: str = "", *, uri_host: str = ""):
        self.status = status  # ok | auth | network | config | error
        self.hint = hint
        self.uri_host = uri_host

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def message(self) -> str:
        host = f" @ {self.uri_host}" if self.uri_host else ""
        if self.ok:
            return f"✓ MongoDB reachable{host}"
        prefix = {
            "auth": "✗ MongoDB authentication/authorization failed",
            "network": "✗ MongoDB unreachable (network/IP)",
            "config": "✗ MongoDB configuration invalid",
            "error": "✗ MongoDB error",
        }.get(self.status, "✗ MongoDB")
        return f"{prefix}{host}"


def diagnose_mongo(cfg: Config) -> MongoDiagnosis:
    """Connect + ping, returning a structured diagnosis with actionable hints.

    Distinguishes the common Atlas failure modes so the setup UI can tell the
    user exactly what to fix.
    """
    if not cfg.is_mongo_configured():
        return MongoDiagnosis("config", "MONGODB_URI is not set.")

    host = _mongo_host(cfg.mongodb_uri)
    d = MongoDiagnosis("error", uri_host=host)
    try:
        client = MongoClient(cfg.mongodb_uri, **MONGO_CLIENT_KWARGS)
        client.admin.command("ping")
        d.status = "ok"
        d.hint = ""
        try:
            client.close()
        except Exception:  # noqa: BLE001 — best-effort cleanup, non-fatal
            log.debug("diagnose_mongo: client.close() failed (non-fatal)")
        return d
    except OperationFailure as exc:
        # Auth errors: code 18 = auth failed; various codes for authz.
        code = getattr(exc, "code", None) or ""
        msg = str(exc)
        if (
            code in (13, 18, 334, 18)
            or "auth" in msg.lower()
            or "not authorized" in msg.lower()
        ):
            d.status = "auth"
            d.hint = (
                "Authentication failed. Check the username/password in MONGODB_URI.\n"
                "  • Atlas → Database Access → confirm the user exists and the password matches.\n"
                "  • The password in the URI must be URL-encoded (e.g. '@' → '%40', '/' → '%2F').\n"
                f"  • Server said (code {code}): {msg}"
            )
        else:
            d.status = "error"
            d.hint = f"MongoDB rejected the operation (code {code}): {msg}"
        return d
    except pymongo.errors.ServerSelectionTimeoutError as exc:
        d.status = "network"
        d.hint = (
            f"Could not reach MongoDB within {MONGO_TIMEOUT_MS // 1000}s: {exc}\n"
            "Most common causes:\n"
            "  • Your IP is not in the Atlas allowlist. Atlas → Network Access → add your current IP "
            "(or 0.0.0.0/0 for testing).\n"
            "  • Wrong cluster host in the URI — re-copy it from Atlas → Connect → Drivers.\n"
            "  • A firewall/proxy is blocking outbound port 27017 (or :443 for mongodb+srv)."
        )
        return d
    except (ConfigurationError, ValueError) as exc:
        d.status = "config"
        d.hint = f"The MONGODB_URI is malformed: {exc}"
        return d
    except Exception as exc:  # noqa: BLE001
        d.status = "error"
        d.hint = f"Unexpected error: {type(exc).__name__}: {exc}"
        return d


def _mongo_host(uri: str) -> str:
    """Best-effort extraction of the host portion of a Mongo URI for display."""
    try:
        no_creds = uri.split("@", 1)[-1]
        return no_creds.split("/", 1)[0] or ""
    except Exception:  # noqa: BLE001 — best-effort string parse
        return ""


class MemoryStore:
    """Coordinates Mongo index + R2 content for the memory skill."""

    def __init__(self, cfg: Config, *, mongo_client: Optional[MongoClient] = None,
                 recovery: bool = False):
        if not cfg.is_complete():
            raise StoreError("Configuration incomplete: " + ", ".join(cfg.missing()))
        self._cfg = cfg
        # R2 client (lazy boto3 session).
        self._r2 = R2Client(cfg)
        # Mongo — allow injecting a mock client for tests.
        self._client = mongo_client or MongoClient(
            cfg.mongodb_uri, **MONGO_CLIENT_KWARGS
        )
        self._db = self._client[cfg.mongodb_db]
        if not recovery and self._db.system_restore_journal.find_one({"_id": "restore"}, {"_id": 1}):
            raise StoreError("Offline recovery in progress")
        self._coll = self._db[cfg.memory_collection]
        self._history = self._db[f"{cfg.memory_collection}_history"]
        self._mutations = self._db["memory_mutations"]
        self._embedder = get_embedder(cfg)
        self._indexes_ready = False

    # ── Indexes ──────────────────────────────────────────────────────
    def ensure_indexes(self) -> None:
        """Create Mongo indexes if missing. Idempotent."""
        coll_key = (self._cfg.mongodb_db, self._cfg.memory_collection)
        if coll_key in _INDEXES_ENSURED or self._indexes_ready:
            self._indexes_ready = True
            return
        coll = self._coll
        # Text index across the searchable fields (weights favour content).
        try:
            coll.create_index(
                [("content", TEXT), ("tags", TEXT), ("title", TEXT)],
                name="text_content_tags",
                weights={"content": 3, "tags": 2, "title": 2},
                default_language="english",
            )
        except OperationFailure as exc:
            # "already exists" with a different spec is the common case on
            # re-runs; tolerate it.
            if "already exists with different options" not in str(exc):
                raise
        coll.create_index(
            [("scope", ASCENDING), ("project", ASCENDING), ("type", ASCENDING)],
            name="scope_project_type",
        )
        coll.create_index([("tags", ASCENDING)], name="tags")
        coll.create_index([("pinned", ASCENDING), ("created_at", -1), ("_id", -1)],
                          name="context_pins", partialFilterExpression={"pinned": True})
        coll.create_index([("r2_key", ASCENDING)], name="r2_key_unique", unique=True)
        coll.create_index(
            [("expires_at", ASCENDING)], name="expires_ttl", expireAfterSeconds=0
        )
        self._indexes_ready = True
        _INDEXES_ENSURED.add(coll_key)

    def resolve_workspace_input(
        self,
        workspace: Optional[str],
        project: Optional[str],
        *,
        allow_unassigned: bool = False,
    ) -> Optional[str]:
        """Resolve new workspace and legacy project inputs; reject conflicts."""
        workspace_value = organization.resolve_workspace(
            self._db, workspace, allow_unassigned=allow_unassigned
        ) if workspace is not None else None
        project_value = organization.resolve_workspace(
            self._db, project, allow_unassigned=allow_unassigned
        ) if project is not None else None
        if workspace_value is not None and project_value is not None and workspace_value != project_value:
            raise organization.OrganizationValidationError(
                "workspace and project refer to different workspaces"
            )
        return workspace_value if workspace_value is not None else project_value

    def _workspace_filter(
        self, workspace: Optional[str], project: Optional[str], *,
        include_archived_workspaces: bool = False,
    ) -> tuple[Dict[str, Any], Optional[str], Optional[str]]:
        """Build a canonical+legacy query and return resolved/policy inputs."""
        resolved = self.resolve_workspace_input(
            workspace, project, allow_unassigned=True
        )
        if resolved is None:
            if include_archived_workspaces:
                return {}, resolved, project
            archived_slugs, archived_projects = organization.archived_workspace_values(self._db)
            if not archived_slugs:
                return {}, resolved, project
            return {
                "$and": [
                    {"workspace_slug": {"$nin": archived_slugs}},
                    {"project": {"$nin": archived_projects}},
                ]
            }, resolved, project
        if resolved == "__unassigned__":
            return {"workspace_slug": None, "project": None}, resolved, project
        if workspace is None and project is not None and not organization.auth_enabled():
            # Before canonical reads are enabled, legacy project filters remain
            # authoritative even when shadow fields happen to be populated.
            return {"project": project}, resolved, project
        raw = workspace if workspace is not None else project
        values = organization.workspace_project_values(self._db, raw or resolved)
        return {
            "$or": [
                {"workspace_slug": resolved},
                {"project": {"$in": values}},
            ]
        }, resolved, project

    def _access_filter(
        self,
        filt: Dict[str, Any],
        access: Optional[MemoryAccessContext],
        *,
        operation_scope: str,
        project: Optional[str] = None,
        scope: Optional[str] = None,
        tags: Optional[List[str]] = None,
        constraint: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Apply caller policy at the store boundary, in addition to legacy filters."""
        filt = _with_constraint(filt, constraint)
        if access is None:
            return filt
        access.require(operation_scope)
        access.assert_filters(project=project, scope=scope, tags=tags)
        return _with_constraint(filt, access.query_constraint())

    def _assert_access(
        self,
        access: Optional[MemoryAccessContext],
        doc: Dict[str, Any],
        *,
        operation_scope: str = "memory:read",
    ) -> None:
        if access is not None:
            access.assert_access(doc, scope=operation_scope)

    def _validate_id(self, memory_id: str) -> str:
        """Reject ids that are malformed or already present."""
        if not _ID_RE.match(memory_id or ""):
            raise StoreError(
                f"invalid memory id: {memory_id!r} (use 1-64 letters, digits, '_' or '-')"
            )
        if self._coll.find_one({"_id": memory_id}):
            raise StoreError(f"memory already exists: {memory_id}")
        return memory_id

    def _embed(self, title: Optional[str], content: Optional[str]) -> Optional[List[float]]:
        """Embed title+content via the configured provider (best-effort)."""
        if self._embedder is None:
            return None
        text = f"{title or ''}\n{content or ''}".strip()
        if not text:
            return None
        # Workers AI rejects oversized payloads (skill dumps can be MBs).
        if len(text) > _EMBED_MAX_CHARS:
            text = text[:_EMBED_MAX_CHARS]
        try:
            return self._embedder.embed_one(text)
        except Exception:  # noqa: BLE001 — embedding must never break a write
            log.warning("embedding failed", exc_info=True)
            return None

    # ── Store ────────────────────────────────────────────────────────
    @property
    def default_scope(self) -> str:
        """Scope applied when a store() call omits one."""
        return self._cfg.default_scope or schema.DEFAULT_SCOPE

    def store(
        self,
        *,
        content: str,
        title: Optional[str] = None,
        type: str = schema.DEFAULT_TYPE,
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        agent: Optional[str] = None,
        source: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        importance: Optional[str] = None,
        pinned: Optional[bool] = None,
        expires_at: datetime | str | None = None,
        memory_id: Optional[str] = None,
        _restore_fields: Optional[dict] = None,
        owner: Optional[str] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Create a new memory: write .md to R2, then index in Mongo."""
        self.ensure_indexes()
        priority = _priority("normal" if importance is None else importance,
                             False if pinned is None else pinned)
        expires_at = _expiry(expires_at)
        content = (content or "").strip()
        if not content:
            raise StoreError("content is required")
        if not title:
            title = content.splitlines()[0][:80] if content else None

        if not schema.is_valid_type(type):
            raise StoreError(f"invalid type: {type!r}")
        resolved_workspace = self.resolve_workspace_input(workspace, project)
        organization.assert_workspace_writable(self._db, resolved_workspace)
        warnings: List[Dict[str, str]] = []
        workspace_def = (
            self._db["workspaces"].find_one({"slug": resolved_workspace})
            if resolved_workspace else None
        )
        if scope is None:
            default_scope = (workspace_def or {}).get("default_scope")
            scope = default_scope if schema.is_valid_scope(default_scope) else self.default_scope
            if default_scope and scope != default_scope:
                warnings.append({"field": "scope", "code": "invalid_default", "message": "Workspace default scope was ignored."})
            elif default_scope and access is not None:
                try:
                    access.assert_write({
                        "project": resolved_workspace, "workspace_slug": resolved_workspace,
                        "scope": scope, "tags": [], **organization.canonical_fields(resolved_workspace, []),
                    })
                except AccessDenied:
                    scope = self.default_scope
                    warnings.append({"field": "scope", "code": "default_not_allowed", "message": "Workspace default scope was omitted because it is not allowed for this principal."})
        if tags is None:
            tags = list((workspace_def or {}).get("default_tags") or [])
            if access is not None and tags:
                allowed_defaults: List[str] = []
                for default_tag in tags:
                    try:
                        access.assert_write({
                            "project": resolved_workspace, "workspace_slug": resolved_workspace,
                            "scope": scope, "tags": [default_tag],
                            **organization.canonical_fields(resolved_workspace, [default_tag]),
                        })
                        allowed_defaults.append(default_tag)
                    except AccessDenied:
                        warnings.append({"field": "tags", "code": "default_not_allowed", "message": f"Workspace default tag '{default_tag}' was omitted because it is not allowed for this principal."})
                tags = allowed_defaults
        if not schema.is_valid_scope(scope):
            raise StoreError(f"invalid scope: {scope!r}")
        write_project = (
            resolved_workspace
            if workspace is not None or organization.dual_write_enabled()
            else project
        )

        if memory_id is not None:
            mid = _validate_id(memory_id)
            if self._coll.find_one({"_id": mid}):
                raise StoreError(f"memory_id already exists: {mid}")
        else:
            mid = _new_id()
        key = schema.r2_key_for(mid)
        now = _now()

        dual_write = organization.dual_write_enabled()
        if access is not None:
            access.require("memory:write")
            if organization.auth_enabled() and not dual_write:
                raise AccessDenied("canonical organization dual-write must be enabled before writes")
        if organization.auth_enabled() and dual_write:
            tags = organization.validate_tag_registry(self._db, list(tags or []), access)
        org_fields = (
            organization.canonical_fields(write_project, list(tags or []))
            if dual_write
            else {}
        )
        if access is not None:
            access.assert_write({
                "project": write_project,
                "scope": scope,
                "tags": list(tags or []),
                **org_fields,
            })
            if (
                getattr(access.identity, "kind", None) != "admin"
                and getattr(access.identity, "memory_access", "own") == "own"
            ):
                owner = access.write_owner()
        stored_project = org_fields.get("workspace_slug") if dual_write else write_project
        stored_tags = org_fields.get("tag_slugs", list(tags or []))
        meta = {
            "id": mid,
            "title": title,
            "type": type,
            "tags": stored_tags,
            "scope": scope,
            "project": stored_project,
            "agent": agent,
            "source": source,
            "owner": owner,
            "created_at": now,
            "updated_at": now,
            **priority,
            "expires_at": expires_at,
        }
        if _restore_fields:
            if access is not None:
                raise AccessDenied("Restore is restricted to the backup service")
            for field in ("related_ids", "created_at", "updated_at"):
                if field in _restore_fields:
                    meta[field] = _restore_fields[field]
        md = schema.render_markdown(meta, content)

        # 1. R2 first.
        try:
            etag, size = self._r2.put_md(key, md, if_none_match="*")
        except R2Conflict as exc:
            try:
                existing_md = self._r2.get_md(key)
                existing_meta, existing_content = schema.parse_markdown(existing_md)
                head = self._r2.head(key) or {}
            except R2Error:
                raise StoreError(
                    f"memory already exists or was concurrently created: {mid}"
                ) from exc
            existing_meta.setdefault("importance", "normal")
            existing_meta.setdefault("pinned", False)
            proposed_meta, _ = schema.parse_markdown(md)
            for parsed in (existing_meta, proposed_meta):
                parsed["related_ids"] = parsed.get("related_ids") or []
            comparable = (
                "id", "title", "type", "tags", "scope", "project", "agent",
                "source", "owner", "related_ids", "expires_at", "importance", "pinned",
            )
            if existing_content.strip() != content or any(
                existing_meta.get(field) != proposed_meta.get(field)
                for field in comparable
            ):
                raise StoreError(
                    f"R2 object already exists with different content: {mid}"
                ) from exc
            etag = (head.get("etag") or "").strip('"')
            size = int(head.get("bytes") or len(existing_md.encode("utf-8")))
        except R2Error:
            log.exception("store: R2 write failed for %s", key)
            raise

        # 2. Mongo index.
        doc = schema.build_index_doc(
            memory_id=mid,
            content=content,
            title=title,
            type_=meta["type"],
            tags=meta["tags"],
            scope=meta["scope"],
            project=stored_project,
            agent=agent,
            source=source,
            metadata=metadata or {},
            r2_etag=etag,
            bytes_=size,
            created_at=now,
            updated_at=now,
            expires_at=expires_at,
            owner=owner,
            workspace_slug=org_fields.get("workspace_slug"),
            tag_slugs=org_fields.get("tag_slugs"),
            organization_schema_version=org_fields.get("organization_schema_version", 0),
        )
        doc.update(priority)
        if _restore_fields:
            for field in ("related_ids", "version", "created_at", "updated_at", "archived_at"):
                if field in _restore_fields:
                    doc[field] = _restore_fields[field]
        vec = self._embed(title, content)
        if vec is not None:
            doc["embedding"] = vec
            doc["embedding_model"] = self._cfg.embedding_model
        try:
            self._coll.insert_one(doc)
        except Exception:
            # Mongo failed after R2 wrote. A concurrent explicit-ID create may
            # have won the index race and already own the R2 key, so never
            # delete here: leave the object for `memory repair`.
            log.exception("store: Mongo insert failed for %s", mid)
            try:
                existing = self._coll.find_one({"_id": mid}, {"r2_etag": 1})
            except Exception:  # noqa: BLE001 — deciding whether R2 is shared
                existing = None
            if existing is not None:
                log.error(
                    "store: explicit-id create for %s lost a race; leaving R2 untouched",
                    mid,
                )
            else:
                log.warning(
                    "store: retaining orphan R2 object %s for `memory repair`", key
                )
            raise StoreError(f"Failed to index memory {mid}") from None
        result = schema.public_view(doc)
        if warnings:
            result["warnings"] = warnings
        return result

    # ── Search ───────────────────────────────────────────────────────
    def _preview(self, doc: Dict[str, Any], *, with_score: bool = False) -> Dict[str, Any]:
        view = schema.public_view(doc)  # drops `embedding`
        view.pop("content", None)
        view["snippet"] = schema.snippet(doc.get("content", ""), length=160)
        if with_score:
            view["score"] = doc.get("score")
        return view

    def _keyword_search(
        self, q: str, base_filt: Dict[str, Any], limit_n: int, skip_n: int
    ) -> List[Dict[str, Any]]:
        filt = dict(base_filt)
        filt["$text"] = {"$search": q}
        results: List[Dict[str, Any]] = []
        projection: Dict[str, Any] = {"embedding": 0, "score": {"$meta": "textScore"}}
        try:
            cursor = self._coll.find(filt, projection).sort(
                [("score", {"$meta": "textScore"})]
            )
            if skip_n:
                cursor = cursor.skip(skip_n)
            for doc in cursor.limit(limit_n):
                results.append(self._preview(doc, with_score=True))
        except (OperationFailure, TypeError, NotImplementedError):
            # mongomock / no $text index → escaped regex scan.
            results.clear()
            regex = _safe_regex(q)
            fb = dict(base_filt)
            if regex:
                # Workspace selectors may already contain a top-level $or.
                matches = {"$or": [{"content": regex}, {"title": regex}, {"tags": regex}]}
                fb = _with_constraint(fb, matches)
            cursor = self._coll.find(fb, {"embedding": 0})
            if skip_n:
                cursor = cursor.skip(skip_n)
            for doc in cursor.limit(limit_n):
                results.append(self._preview(doc, with_score=True))
        return results

    def _filtered_previews(
        self, base_filt: Dict[str, Any], limit_n: int, skip_n: int
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        cursor = self._coll.find(base_filt, {"embedding": 0}).sort(
            [("created_at", -1), ("_id", -1)]
        )
        if skip_n:
            cursor = cursor.skip(skip_n)
        for doc in cursor.limit(limit_n):
            out.append(self._preview(doc))
        return out

    def _semantic_search(
        self, q: str, base_filt: Dict[str, Any], limit_n: int, skip_n: int = 0
    ) -> List[Dict[str, Any]]:
        if self._embedder is None:
            return []
        qv = self._embedder.embed_one(q)
        filt = dict(base_filt)
        filt["embedding"] = {"$ne": None}
        ranked: List[tuple] = []
        for doc in self._coll.find(filt):
            emb = doc.get("embedding")
            if not emb:
                continue
            ranked.append((cosine(qv, emb), doc))
        ranked.sort(key=lambda t: -t[0])
        start = max(0, int(skip_n))
        sliced = ranked[start : start + limit_n]
        out: List[Dict[str, Any]] = []
        for score, doc in sliced:
            row = self._preview(doc)
            row["score"] = round(float(score), 4)
            out.append(row)
        return out

    @staticmethod
    def _rrf(
        keyword: List[Dict[str, Any]], vector: List[Dict[str, Any]], limit_n: int, k: int = 60
    ) -> List[Dict[str, Any]]:
        """Reciprocal Rank Fusion of keyword + vector rankings."""
        scores: Dict[str, float] = {}
        items: Dict[str, Dict[str, Any]] = {}
        for lst in (keyword, vector):
            for i, row in enumerate(lst):
                rid = row.get("id")
                if not rid:
                    continue
                scores[rid] = scores.get(rid, 0.0) + 1.0 / (k + i + 1)
                items.setdefault(rid, row)
        out: List[Dict[str, Any]] = []
        for rid in sorted(scores, key=lambda r: -scores[r])[:limit_n]:
            row = dict(items[rid])
            row["score"] = round(scores[rid], 5)
            out.append(row)
        return out

    def _current_filter(self, filt: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve replacements before pagination, including broken chains."""
        now = _now()
        hidden = self._db.quality_edges.distinct(
            "source", {"reversed_at": None, "effective_at": {"$lte": now}}
        )
        # Inputs may include offsets or date-only strings. Compare instants, not strings.
        dated = {"type": "decision", "$or": [
            {"metadata.effective_at": {"$ne": None}},
            {"metadata.effective_until": {"$ne": None}},
        ]}
        for row in self._coll.find(_with_constraint(filt, dated), {
                "metadata.effective_at": 1, "metadata.effective_until": 1}):
            meta = row.get("metadata") or {}
            try:
                if ((meta.get("effective_at") and _date(meta["effective_at"]) > now)
                        or (meta.get("effective_until") and _date(meta["effective_until"]) <= now)):
                    hidden.append(row["_id"])
            except ValueError:
                hidden.append(row["_id"])
        return _with_constraint(filt, {"_id": {"$nin": hidden}}) if hidden else filt

    def search(
        self,
        query: str,
        *,
        tags: Optional[List[str]] = None,
        tag_match: str = "any",
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        type: Optional[str] = None,
        agent: Optional[str] = None,
        since: Optional[datetime] = None,
        limit: int = 20,
        skip: int = 0,
        owner: Optional[str] = None,
        status: str = "active",
        mode: str = "hybrid",
        include_superseded: bool = False,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
        include_archived_workspaces: bool = False,
    ) -> List[Dict[str, Any]]:
        """Search memories — ``mode`` = keyword | semantic | hybrid (default).

        Hybrid fuses keyword ($text/regex) and vector cosine via RRF. Falls back
        to keyword when semantic search isn't configured or the query embed fails.
        ``skip`` applies to keyword, semantic, and hybrid result lists.
        """
        self.ensure_indexes()
        q = (query or "").strip()
        limit_n = max(1, min(int(limit), 200))
        skip_n = max(0, int(skip))
        workspace_filter, resolved_workspace, _ = self._workspace_filter(
            workspace, project, include_archived_workspaces=include_archived_workspaces
        )
        base = _build_filter(
            tags=tags, tag_match=tag_match, scope=scope, type=type, agent=agent,
            since=since, owner=owner, status=status,
        )
        base_filt = self._access_filter(
            _with_constraint(base, workspace_filter or None),
            access,
            operation_scope="memory:read",
            project=(resolved_workspace if organization.auth_enabled() else (project or workspace)),
            scope=scope,
            tags=tags,
            constraint=constraint,
        )
        if not include_superseded:
            base_filt = self._current_filter(base_filt)
        if not q:
            return self._filtered_previews(base_filt, limit_n, skip_n)
        if mode == "keyword" or self._embedder is None:
            return self._keyword_search(q, base_filt, limit_n, skip_n)
        try:
            if mode == "semantic":
                return self._semantic_search(q, base_filt, limit_n, skip_n)
            window = skip_n + limit_n
            keyword = self._keyword_search(q, base_filt, window, 0)
            vector = self._semantic_search(q, base_filt, window, 0)
            fused = self._rrf(keyword, vector, window)
            return fused[skip_n : skip_n + limit_n]
        except Exception:  # noqa: BLE001 — never fail a search on embeddings
            log.warning("semantic search failed", exc_info=True)
            return self._keyword_search(q, base_filt, limit_n, skip_n)

    # ── Embeddings (semantic search) ─────────────────────────────────
    def embedding_status(self) -> Dict[str, Any]:
        """Embedding coverage for the configured model (read-only counts)."""
        configured = self._embedder is not None
        model = (self._cfg.embedding_model or "") if configured else ""
        total = current = missing = stale = 0
        try:
            total = self._coll.count_documents({})
            missing = self._coll.count_documents(
                {
                    "$or": [
                        {"embedding": {"$exists": False}},
                        {"embedding": None},
                        {"embedding": []},
                    ]
                }
            )
            has_vec = {"embedding.0": {"$exists": True}}
            if configured and model:
                current = self._coll.count_documents(
                    {**has_vec, "embedding_model": model}
                )
                stale = self._coll.count_documents(
                    {
                        **has_vec,
                        "$or": [
                            {"embedding_model": {"$exists": False}},
                            {"embedding_model": None},
                            {"embedding_model": {"$ne": model}},
                        ],
                    }
                )
            else:
                stale = self._coll.count_documents(has_vec)
        except Exception:  # noqa: BLE001 — status must never fail the dashboard
            log.warning("embedding status failed", exc_info=True)
        return {
            "configured": configured,
            "model": model,
            "total": total,
            "current": current,
            "missing": missing,
            "stale": stale,
        }

    def embed_backfill(self, *, limit: Optional[int] = None) -> Dict[str, int]:
        """Embed memories that lack an embedding (or use another model)."""
        if self._embedder is None:
            return {"embedded": 0, "total": 0, "skipped": 0, "configured": 0}
        model = self._cfg.embedding_model
        self.ensure_indexes()
        cursor = self._coll.find({}, {"content": 1, "title": 1, "embedding": 1, "embedding_model": 1})
        if limit:
            cursor = cursor.limit(int(limit))
        total = 0
        embedded = 0
        for doc in cursor:
            total += 1
            if doc.get("embedding") and doc.get("embedding_model") == model:
                continue
            vec = self._embed(doc.get("title"), doc.get("content"))
            if not vec:
                continue
            self._coll.update_one(
                {"_id": doc["_id"]},
                {"$set": {"embedding": vec, "embedding_model": model}},
            )
            embedded += 1
        return {"embedded": embedded, "total": total, "skipped": total - embedded, "configured": 1}

    # ── Dedup / merge ────────────────────────────────────────────────
    def duplicates(
        self,
        *,
        threshold: float = 0.9,
        limit: int = 50,
        owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> List[Dict[str, Any]]:
        """Groups of near-duplicate active memories (cosine >= threshold)."""
        self.ensure_indexes()
        q: Dict[str, Any] = {"archived_at": None, "embedding": {"$ne": None}}
        if owner is not None:
            q["owner"] = owner
        q = self._access_filter(
            q, access, operation_scope="memory:read", constraint=constraint
        )
        docs = list(self._coll.find(q, {"title": 1, "type": 1, "embedding": 1}))
        n = len(docs)
        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i in range(n):
            for j in range(i + 1, n):
                if cosine(docs[i]["embedding"], docs[j]["embedding"]) >= threshold:
                    parent[find(i)] = find(j)

        groups: Dict[int, List[Dict[str, Any]]] = {}
        for i in range(n):
            groups.setdefault(find(i), []).append(docs[i])
        out: List[Dict[str, Any]] = []
        for members in groups.values():
            if len(members) < 2:
                continue
            out.append(
                {
                    "ids": [str(m["_id"]) for m in members],
                    "titles": [m.get("title") for m in members],
                }
            )
        out.sort(key=lambda g: -len(g["ids"]))
        return out[: max(1, int(limit))]

    def merge(
        self, keep_id: str, merge_ids: List[str], *, owner: Optional[str] = None,
        expected_versions: Optional[Dict[str, int]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Merge duplicates into keep_id: union tags + links, archive the rest."""
        if access is not None:
            access.require("memory:write")
        keep = self._require(keep_id)
        self._assert_access(access, keep, operation_scope="memory:write")
        if owner is not None and (keep.get("owner") or None) != owner:
            raise StoreError("forbidden")
        tags = list(dict.fromkeys(keep.get("tags") or []))
        links = list(keep.get("related_ids") or [])
        merged: List[str] = []
        for mid in merge_ids:
            if not mid or mid == keep_id:
                continue
            d = self._coll.find_one({"_id": mid})
            if not d:
                continue
            try:
                self._assert_access(access, d, operation_scope="memory:write")
            except AccessDenied:
                continue
            if owner is not None and (d.get("owner") or None) != owner:
                continue
            for t in d.get("tags") or []:
                if t not in tags:
                    tags.append(t)
            for r in d.get("related_ids") or []:
                if r not in links and r != keep_id:
                    links.append(r)
            merged.append(mid)
        if merged:
            self.update(keep_id, tags=tags, related_ids=links, access=access,
                        expected_version=(expected_versions or {}).get(keep_id))
            # Archive only after the retained memory safely contains the union.
            for mid in merged:
                self._set_archived(mid, _now(), access=access,
                                   expected_version=(expected_versions or {}).get(mid))
        return {"kept": keep_id, "merged": merged, "count": len(merged)}

    def count(
        self,
        *,
        query: str = "",
        tags: Optional[List[str]] = None,
        tag_match: str = "any",
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        type: Optional[str] = None,
        agent: Optional[str] = None,
        since: Optional[datetime] = None,
        owner: Optional[str] = None,
        status: str = "active",
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
        include_archived_workspaces: bool = False,
    ) -> int:
        """Count memories matching the same filters as list/search."""
        self.ensure_indexes()
        q = (query or "").strip()
        workspace_filter, resolved_workspace, _ = self._workspace_filter(
            workspace, project, include_archived_workspaces=include_archived_workspaces
        )
        base_filter = _build_filter(
            tags=tags, tag_match=tag_match, scope=scope, type=type, agent=agent,
            since=since, owner=owner, status=status,
        )
        base = self._access_filter(
            _with_constraint(base_filter, workspace_filter or None),
            access,
            operation_scope="memory:read",
            project=(resolved_workspace if organization.auth_enabled() else (project or workspace)),
            scope=scope,
            tags=tags,
            constraint=constraint,
        )

        if q:
            filt = dict(base)
            filt["$text"] = {"$search": q}
            try:
                return int(self._coll.count_documents(filt))
            except Exception:  # noqa: BLE001 — mongomock / no $text index
                regex = _safe_regex(q)
                fb_filt = dict(base)
                if regex:
                    fb_filt["$or"] = [{"content": regex}, {"title": regex}, {"tags": regex}]
                return int(self._coll.count_documents(fb_filt))
        return int(self._coll.count_documents(base))

    # ── Get / download ───────────────────────────────────────────────
    def get(
        self, memory_id: str, *, include_content: bool = True,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Return the index doc (metadata). Content is fetched from R2
        only when include_content=True."""
        if access is not None:
            access.require("memory:read")
        doc = self._require(memory_id)
        self._assert_access(access, doc)
        view = schema.public_view(doc)
        if include_content:
            try:
                md = self._r2.get_md(doc["r2_key"])
            except R2Error as exc:
                raise StoreError(
                    f"Content missing in R2 for {memory_id}: {exc}"
                ) from exc
            # Return just the body (strip YAML frontmatter); download() keeps
            # the full .md.
            _, body = schema.parse_markdown(md)
            view["content"] = body
        return view

    def download(
        self, memory_id: str, *, url: bool = False,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Fetch the .md from R2 (body) and/or a presigned URL."""
        if access is not None:
            access.require("memory:read")
        doc = self._require(memory_id)
        self._assert_access(access, doc)
        out: Dict[str, Any] = {"id": str(doc["_id"]), "r2_key": doc["r2_key"]}
        if url:
            out["url"] = self._r2.presign(doc["r2_key"])
            public = self._r2.public_url(doc["r2_key"])
            if public:
                out["public_url"] = public
        else:
            try:
                out["markdown"] = self._r2.get_md(doc["r2_key"])
            except R2Error as exc:
                raise StoreError(
                    f"Content missing in R2 for {memory_id}: {exc}"
                ) from exc
        return out

    # ── Update ───────────────────────────────────────────────────────
    def update(
        self,
        memory_id: str,
        *,
        content: Optional[str] = None,
        title: Optional[str] = None,
        type: Optional[str] = None,
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        unassign_workspace: bool = False,
        agent: Optional[str] = None,
        source: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        importance: Optional[str] = None,
        pinned: Optional[bool] = None,
        expires_at: datetime | str | None = None,
        expected_version: Optional[int] = None,
        expected_etag: Optional[str] = None,
        related_ids: Optional[List[str]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Update an existing memory: rewrite R2 .md, then update Mongo.

        When ``expected_version`` or ``expected_etag`` is set, fail with
        ``Conflict`` if the stored document does not match (compare-and-swap).
        """
        if access is not None:
            access.require("memory:write")
        doc = self._require(memory_id)
        self._assert_access(access, doc, operation_scope="memory:write")
        now = _now()
        priority = _priority(doc.get("importance", "normal") if importance is None else importance,
                             doc.get("pinned", False) if pinned is None else pinned)
        expires_at = _expiry(expires_at)
        current_ver = _doc_version(doc)
        if expected_version is not None and int(expected_version) != current_ver:
            raise Conflict(
                f"version mismatch: expected {expected_version}, current {current_ver}"
            )
        if expected_etag is not None and expected_etag != (doc.get("r2_etag") or ""):
            raise Conflict("etag mismatch")

        if type is not None and not schema.is_valid_type(type):
            raise StoreError(f"invalid type: {type}")
        if scope is not None and not schema.is_valid_scope(scope):
            raise StoreError(f"invalid scope: {scope}")

        new_content = content.strip() if content is not None else doc.get("content", "")
        if not new_content:
            raise StoreError("content cannot be empty")
        new_title = title if title is not None else doc.get("title")
        if not new_title and new_content:
            new_title = new_content.splitlines()[0][:80]

        if type is not None and not schema.is_valid_type(type):
            raise StoreError(f"invalid type: {type!r}")
        if scope is not None and not schema.is_valid_scope(scope):
            raise StoreError(f"invalid scope: {scope!r}")

        dual_write = organization.dual_write_enabled()
        if unassign_workspace:
            requested_workspace = None
            requested_project = None
        elif workspace is not None or project is not None:
            requested_workspace = self.resolve_workspace_input(workspace, project)
            organization.assert_workspace_writable(self._db, requested_workspace)
            requested_project = (
                requested_workspace if workspace is not None or dual_write else project
            )
        else:
            requested_workspace = doc.get("workspace_slug")
            if "workspace_slug" not in doc:
                requested_workspace = self.resolve_workspace_input(None, doc.get("project"))
            requested_project = doc.get("project")
        requested_tags = list(tags) if tags is not None else list(doc.get("tags") or [])
        if access is not None and organization.auth_enabled() and dual_write and tags is not None:
            access.require("memory:write")
        if organization.auth_enabled() and dual_write and tags is not None:
            requested_tags = organization.validate_tag_registry(self._db, requested_tags, access)
        requested_org_fields = (
            organization.canonical_fields(requested_workspace, requested_tags)
            if dual_write
            else {}
        )
        if access is not None:
            access.require("memory:write")
            if organization.auth_enabled():
                if not dual_write and (project is not None or workspace is not None or tags is not None or unassign_workspace):
                    raise AccessDenied("canonical organization dual-write must be enabled before organization edits")
                auth_fields = organization.canonical_fields(requested_workspace, requested_tags)
                if not unassign_workspace and project is None and workspace is None and "workspace_slug" in doc:
                    auth_fields["workspace_slug"] = doc.get("workspace_slug")
                if tags is None and "tag_slugs" in doc:
                    auth_fields["tag_slugs"] = list(doc.get("tag_slugs") or [])
                if not dual_write and project is None and workspace is None and tags is None and not unassign_workspace:
                    auth_fields["organization_schema_version"] = doc.get("organization_schema_version", 0)
                access.assert_write({
                    "project": (requested_workspace if organization.auth_enabled() else requested_project),
                    "scope": scope if scope is not None else doc.get("scope"),
                    "tags": requested_tags,
                    **auth_fields,
                })
        # Existing raw project/tag spellings survive content-only edits. An
        # explicit organization edit writes canonical slugs in frontmatter too.
        if unassign_workspace:
            project = None
        elif workspace is not None and not dual_write:
            project = requested_workspace
        if dual_write and (project is not None or workspace is not None or unassign_workspace):
            project = requested_org_fields["workspace_slug"]
        if dual_write and tags is not None:
            tags = requested_org_fields["tag_slugs"]
        meta = {
            "id": memory_id,
            "title": new_title,
            "type": type if type is not None else doc.get("type", schema.DEFAULT_TYPE),
            "tags": list(tags) if tags is not None else doc.get("tags", []),
            "scope": scope if scope is not None else doc.get("scope", schema.DEFAULT_SCOPE),
            "project": None if unassign_workspace else (project if project is not None else doc.get("project")),
            "agent": agent if agent is not None else doc.get("agent"),
            "source": source if source is not None else doc.get("source"),
            "owner": doc.get("owner"),
            "related_ids": list(related_ids)
            if related_ids is not None
            else doc.get("related_ids"),
            "created_at": doc.get("created_at", now),
            "updated_at": now,
            **priority,
            "expires_at": expires_at
            if expires_at is not None
            else doc.get("expires_at"),
        }
        org_fields = requested_org_fields
        md = schema.render_markdown(meta, new_content)

        # Snapshot the previous R2 body so we can restore if Mongo $set fails.
        prev_md: Optional[str] = None
        try:
            prev_md = self._r2.get_md(doc["r2_key"])
        except R2Error as exc:
            raise StoreError(
                f"Cannot safely update memory without reading its R2 object: {memory_id}"
            ) from exc

        expected_r2_etag = (doc.get("r2_etag") or "").strip('"')
        if not expected_r2_etag:
            head = self._r2.head(doc["r2_key"])
            expected_r2_etag = (head or {}).get("etag", "").strip('"')
        if not expected_r2_etag:
            raise StoreError(f"Cannot safely update memory without an R2 ETag: {memory_id}")

        update_set: Dict[str, Any] = {
            "content": new_content,
            "title": new_title,
            "type": meta["type"],
            "tags": meta["tags"],
            "scope": meta["scope"],
            "updated_at": now,
        }
        update_set.update(priority)
        update_set.update(org_fields)
        if project is not None or workspace is not None or unassign_workspace:
            update_set["project"] = project
        if agent is not None:
            update_set["agent"] = agent
        if source is not None:
            update_set["source"] = source
        if expires_at is not None:
            update_set["expires_at"] = expires_at
        if metadata is not None:
            update_set["metadata"] = dict(metadata)
        if related_ids is not None:
            update_set["related_ids"] = list(related_ids)

        vec = self._embed(new_title, new_content)
        if vec is not None:
            update_set["embedding"] = vec
            update_set["embedding_model"] = self._cfg.embedding_model
        # Legacy docs (created before versioning) count as version 1, so the
        # first PATCH moves them to 2 — clients that saw 1 get a strict increment.
        update_set["version"] = current_ver + 1

        mutation = {
            "_id": memory_id,
            "phase": "prepared",
            "r2_key": doc["r2_key"],
            "expected_version": doc.get("version"),
            "expected_etag": expected_r2_etag,
            "old_body_hash": hashlib.sha256(prev_md.encode("utf-8")).hexdigest(),
            "new_body_hash": hashlib.sha256(md.encode("utf-8")).hexdigest(),
            "set_fields": {k: v for k, v in update_set.items() if k != "content"},
            "created_at": now,
        }
        try:
            self._mutations.insert_one(mutation)
        except DuplicateKeyError as exc:
            raise Conflict(f"memory has a pending mutation: {memory_id}") from exc

        # 1. R2 first, guarded by the exact version read above.
        try:
            etag, size = self._r2.put_md(
                doc["r2_key"], md, if_match=expected_r2_etag
            )
        except R2Conflict as exc:
            self._clear_mutation(memory_id)
            raise Conflict("R2 object changed concurrently") from exc
        except R2Error as exc:
            # The request outcome may be ambiguous after a network failure.
            # Keep the journal entry so repair can inspect the R2 body hash.
            raise StoreError(
                f"R2 update outcome is uncertain; repair mutation for {memory_id}"
            ) from exc

        try:
            self._mutations.update_one(
                {"_id": memory_id, "phase": "prepared"},
                {"$set": {"phase": "r2_written", "new_etag": etag, "bytes": size}},
            )
        except Exception as exc:  # R2 changed; preserve journal for repair.
            raise StoreError(
                f"R2 updated but mutation journal needs repair for {memory_id}"
            ) from exc
        update_set["r2_etag"] = etag
        update_set["bytes"] = size

        # 2. Mongo.

        mongo_filt: Dict[str, Any] = {"_id": memory_id}
        # Compare-and-swap is unconditional: even without a client-supplied
        # version, a concurrent writer between our read and this update must
        # make us lose instead of silently overwriting its result.
        if doc.get("version") is None:
            mongo_filt["version"] = {"$exists": False}
        else:
            mongo_filt["version"] = current_ver
        if expected_etag is not None:
            mongo_filt["r2_etag"] = expected_etag

        try:
            updated = self._coll.find_one_and_update(
                mongo_filt,
                {"$set": update_set},
                return_document=pymongo.ReturnDocument.AFTER,
            )
        except Exception:
            log.exception("update: Mongo update failed for %s", memory_id)
            restored = self._restore_r2_snapshot(
                memory_id, doc["r2_key"], prev_md, expected_etag=etag
            )
            if restored:
                self._clear_mutation(memory_id)
            raise StoreError(f"Failed to update index for {memory_id}") from None
        if updated is None:
            restored = self._restore_r2_snapshot(
                memory_id, doc["r2_key"], prev_md, expected_etag=etag
            )
            if restored:
                self._clear_mutation(memory_id)
            raise Conflict("version mismatch")
        self._clear_mutation(memory_id)
        self._snapshot(doc)
        return schema.public_view(updated)

    def _clear_mutation(self, memory_id: str) -> None:
        try:
            self._mutations.delete_one({"_id": memory_id})
        except Exception:  # noqa: BLE001 — repair can clear the committed journal
            log.exception("could not clear mutation journal for %s", memory_id)

    def _restore_r2_snapshot(
        self,
        memory_id: str,
        r2_key: str,
        prev_md: Optional[str],
        *,
        expected_etag: str,
    ) -> bool:
        """Best-effort R2 rollback after a failed Mongo update.

        Restoration is conditional on the ETag written by this update. A newer
        concurrent R2 body therefore cannot be overwritten, even if Mongo is
        unavailable while handling the failed index update.
        """
        if prev_md is None:
            return False
        try:
            self._r2.put_md(r2_key, prev_md, if_match=expected_etag)
            return True
        except R2Conflict:
            log.error(
                "update: %s lost a write race; conditional R2 rollback did not match, "
                "leaving the current body in place",
                memory_id,
            )
            return False
        except R2Error:
            log.warning("update: could not restore previous R2 body for %s", memory_id)
            return False

    def recover_mutations(self, memory_id: Optional[str] = None) -> Dict[str, Any]:
        """Resolve durable update journals by comparing the actual R2 body.

        An unchanged old body discards an operation that never reached R2. An
        intended new body completes its Mongo CAS. Unknown bodies remain
        journaled for manual repair and are never overwritten.
        """
        query = {"_id": memory_id} if memory_id else {}
        recovered: List[str] = []
        cleared: List[str] = []
        errors: List[Dict[str, str]] = []
        for mutation in self._mutations.find(query):
            mid = str(mutation["_id"])
            try:
                body = self._r2.get_md(mutation["r2_key"])
                body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
                doc = self._coll.find_one({"_id": mid})
                if body_hash == mutation["old_body_hash"]:
                    self._clear_mutation(mid)
                    cleared.append(mid)
                    continue
                if body_hash != mutation["new_body_hash"] or doc is None:
                    raise StoreError("R2 body is neither the recorded old nor new version")

                head = self._r2.head(mutation["r2_key"])
                if head is None:
                    raise StoreError("R2 object disappeared during recovery")
                r2_etag = (head.get("etag") or "").strip('"')
                current_etag = (doc.get("r2_etag") or "").strip('"')
                expected_version = mutation.get("expected_version")
                target_version = int(mutation["set_fields"]["version"])
                if current_etag == r2_etag and _doc_version(doc) == target_version:
                    self._clear_mutation(mid)
                    recovered.append(mid)
                    continue
                if current_etag != mutation["expected_etag"] or _doc_version(doc) != (
                    int(expected_version) if expected_version is not None else 1
                ):
                    raise StoreError("Mongo document changed since the mutation began")

                _, body_text = schema.parse_markdown(body)
                set_fields = dict(mutation["set_fields"])
                set_fields.update(
                    {
                        "content": body_text.strip(),
                        "r2_etag": r2_etag,
                        "bytes": int(head.get("bytes") or len(body.encode("utf-8"))),
                    }
                )
                mongo_filter: Dict[str, Any] = {
                    "_id": mid,
                    "r2_etag": doc.get("r2_etag"),
                }
                if expected_version is None:
                    mongo_filter["version"] = {"$exists": False}
                else:
                    mongo_filter["version"] = expected_version
                updated = self._coll.find_one_and_update(
                    mongo_filter,
                    {"$set": set_fields},
                    return_document=pymongo.ReturnDocument.AFTER,
                )
                if updated is None:
                    raise StoreError("Mongo compare-and-swap failed during recovery")
                self._snapshot(doc)
                self._clear_mutation(mid)
                recovered.append(mid)
            except Exception as exc:  # retain the journal for operator repair
                errors.append({"id": mid, "error": str(exc)})
        return {"recovered": recovered, "cleared": cleared, "errors": errors}

    # ── Delete ───────────────────────────────────────────────────────
    def delete(
        self, memory_id: str, *, access: Optional[MemoryAccessContext] = None
    ) -> Dict[str, Any]:
        """Delete Mongo index FIRST, then R2 content."""
        if access is not None:
            access.require("memory:delete")
        doc = self._require(memory_id)
        self._assert_access(access, doc, operation_scope="memory:delete")
        if self._mutations.find_one({"_id": memory_id}):
            raise Conflict(f"memory has a pending mutation: {memory_id}")
        key = doc["r2_key"]
        delete_filter: Dict[str, Any] = {"_id": memory_id}
        if access is not None:
            access.require("memory:delete")
            delete_filter = _with_constraint(delete_filter, access.query_constraint())
        if "version" in doc:
            delete_filter["version"] = doc["version"]
        else:
            delete_filter["version"] = {"$exists": False}
        try:
            result = self._coll.delete_one(delete_filter)
        except Exception:
            log.exception("delete: Mongo delete failed for %s", memory_id)
            raise StoreError(f"Failed to delete index for {memory_id}") from None
        if not result.deleted_count:
            raise Conflict(f"memory changed concurrently: {memory_id}")
        # Best-effort R2 cleanup; never raise.
        try:
            self._r2.delete(key)
        except R2Error:
            log.warning("delete: R2 cleanup failed for %s", key)
        return {"id": memory_id, "deleted": True}

    # ── Integrity report (read-only) ─────────────────────────────────
    def repair_report(self) -> Dict[str, Any]:
        """Report index/R2 inconsistencies. Never mutates anything.

        Detects Mongo docs whose R2 body is missing, ETag mismatches between
        the index and R2, and `memories/*.md` objects with no Mongo doc.
        """
        docs = list(
            self._coll.find({}, {"_id": 1, "r2_key": 1, "r2_etag": 1})
        )
        indexed: Dict[str, Any] = {}
        missing: List[Dict[str, Any]] = []
        mismatch: List[Dict[str, Any]] = []
        for doc in docs:
            mid = doc.get("_id")
            key = doc.get("r2_key") or schema.r2_key_for(mid)
            indexed[key] = mid
            info = self._r2.head(key)
            if info is None:
                missing.append({"id": mid, "r2_key": key})
                continue
            want = (doc.get("r2_etag") or "").strip('"')
            got = (info.get("etag") or "").strip('"')
            if want and got and want != got:
                mismatch.append(
                    {"id": mid, "r2_key": key, "index_etag": want, "r2_etag": got}
                )
        orphans = [
            {"r2_key": key} for key in self._r2.list_md() if key not in indexed
        ]
        pending_mutations = [
            {"id": item["_id"], "phase": item.get("phase")}
            for item in self._mutations.find({}, {"phase": 1})
        ]
        return {
            "docs": len(docs),
            "r2_objects": len(indexed) + len(orphans),
            "missing_objects": missing,
            "etag_mismatch": mismatch,
            "orphan_objects": orphans,
            "pending_mutations": pending_mutations,
            "consistent": not (missing or mismatch or orphans or pending_mutations),
        }

    # ── Archive / restore ────────────────────────────────────────────
    def archive(
        self, memory_id: str, *, access: Optional[MemoryAccessContext] = None
    ) -> Dict[str, Any]:
        """Soft-delete: mark archived. Content stays in R2 + Mongo."""
        return self._set_archived(memory_id, _now(), access=access)

    def unarchive(
        self, memory_id: str, *, access: Optional[MemoryAccessContext] = None
    ) -> Dict[str, Any]:
        """Restore an archived memory to the active set."""
        return self._set_archived(memory_id, None, access=access)

    def _set_archived(
        self, memory_id: str, when: Optional[datetime], *,
        expected_version: Optional[int] = None,
        expected_archived: Optional[bool] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        if access is not None:
            access.require("memory:write")
        doc = self._require(memory_id)
        self._assert_access(access, doc, operation_scope="memory:write")
        query: Dict[str, Any] = {"_id": memory_id}
        if expected_archived is not None:
            query["archived_at"] = {"$ne": None} if expected_archived else None
        if expected_version is not None:
            if _doc_version(doc) != expected_version:
                raise Conflict("Reviewed source changed")
            query["version"] = doc.get("version")
        if access is not None:
            access.require("memory:write")
            query = _with_constraint(query, access.query_constraint())
        try:
            updated = self._coll.find_one_and_update(
                query,
                {"$set": {"archived_at": when, "updated_at": _now()}},
                return_document=pymongo.ReturnDocument.AFTER,
            )
        except Exception:
            log.exception("archive: Mongo update failed for %s", memory_id)
            raise StoreError(f"Failed to archive {memory_id}") from None
        if updated is None:
            if expected_version is not None:
                raise Conflict("Reviewed source changed")
            raise NotFound(memory_id)
        self._record_lifecycle(updated, "archive" if when else "unarchive")
        return schema.public_view(updated)

    def _record_lifecycle(self, doc, kind):
        try:
            self._db.quality_events.insert_one({
                "memory_id": doc.get("_id") or doc["id"], "kind": kind,
                "version": _doc_version(doc), "at": _now(),
            })
        except Exception:
            log.warning("Could not record lifecycle event", exc_info=True)

    def purge_archived(
        self,
        *,
        before: Optional[datetime] = None,
        owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> int:
        """Hard-delete archived memories (optionally archived before ``before``).

        Pass ``owner`` to restrict the purge to a single owner (own-only tokens
        must not delete other owners' archived memories).

        Returns the number purged. R2 objects are removed best-effort.
        """
        self.ensure_indexes()
        filt: Dict[str, Any] = {"archived_at": {"$ne": None}}
        if owner is not None:
            filt["owner"] = owner
        if before is not None:
            filt["archived_at"] = {"$ne": None, "$lt": before}
        filt = self._access_filter(
            filt, access, operation_scope="memory:delete", constraint=constraint
        )
        removed = 0
        for doc in self._coll.find(
            filt, {"r2_key": 1, "version": 1, "archived_at": 1}
        ):
            mid = str(doc["_id"])
            if self._mutations.find_one({"_id": mid}):
                continue
            key = doc.get("r2_key") or schema.r2_key_for(mid)
            try:
                delete_filter: Dict[str, Any] = {
                    "_id": mid,
                    "archived_at": doc.get("archived_at"),
                }
                if "version" in doc:
                    delete_filter["version"] = doc["version"]
                else:
                    delete_filter["version"] = {"$exists": False}
                result = self._coll.delete_one(delete_filter)
            except Exception:
                log.exception("purge: Mongo delete failed for %s", mid)
                continue
            if not result.deleted_count:
                continue
            try:
                self._r2.delete(key)
            except R2Error:
                log.warning("purge: R2 cleanup failed for %s", key)
            removed += 1
        return removed

    # ── Tags ─────────────────────────────────────────────────────────
    def list_tags(
        self, *, owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> List[Dict[str, Any]]:
        """Distinct tags with counts across active memories."""
        self.ensure_indexes()
        match: Dict[str, Any] = {"archived_at": None}
        if owner is not None:
            match["owner"] = owner
        match = self._access_filter(
            match, access, operation_scope="memory:read", constraint=constraint
        )
        tag_field = "tag_slugs" if organization.auth_enabled() else "tags"
        pipeline = [{"$match": match}, {"$unwind": f"${tag_field}"}]
        allowed_tags = access.tag_allowlist() if access is not None else []
        if allowed_tags:
            pipeline.append({"$match": {tag_field: {"$in": allowed_tags}}})
        pipeline.extend([
            {"$group": {"_id": f"${tag_field}", "count": {"$sum": 1}}},
            {"$sort": {"count": -1, "_id": 1}},
        ])
        try:
            return [
                {"tag": g["_id"], "count": g["count"]}
                for g in self._coll.aggregate(pipeline)
                if g.get("_id")
            ]
        except Exception:  # noqa: BLE001 — best-effort aggregation
            return []

    def rename_tag(
        self,
        old: str,
        new: str,
        *,
        owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> int:
        """Rename (merge) a tag across memories; rewrites Mongo + R2 frontmatter."""
        if not (new or "").strip():
            raise StoreError("new tag name is required")
        return self._retag(
            [old], (new or "").strip(), owner=owner, constraint=constraint, access=access
        )

    def delete_tag(
        self, tag: str, *, owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> int:
        """Remove a tag from every memory."""
        return self._retag([tag], None, owner=owner, constraint=constraint, access=access)

    def _retag(
        self,
        sources: List[str],
        dest: Optional[str],
        *,
        owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> int:
        sources = {(s or "").strip() for s in sources if (s or "").strip()}
        if not sources:
            raise StoreError("tag is required")
        dest = (dest or "").strip() or None
        filt: Dict[str, Any] = {"tags": {"$in": list(sources)}}
        if owner is not None:
            filt["owner"] = owner
        filt = self._access_filter(
            filt, access, operation_scope="memory:write", constraint=constraint
        )
        changed = 0
        for doc in self._coll.find(filt):
            tags = list(doc.get("tags") or [])
            new_tags: List[str] = []
            for t in tags:
                if t in sources:
                    if dest and dest not in new_tags:
                        new_tags.append(dest)
                elif t not in new_tags:
                    new_tags.append(t)
            if new_tags == tags:
                continue
            self.update(str(doc["_id"]), tags=new_tags, access=access)
            changed += 1
        return changed

    # ── Bulk edit ────────────────────────────────────────────────────
    def bulk_edit(
        self,
        memory_ids: List[str],
        *,
        add_tags: Optional[List[str]] = None,
        remove_tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        unassign_workspace: bool = False,
        owner: Optional[str] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Add/remove tags, set scope/workspace, or unassign across many memories."""
        if unassign_workspace and (workspace is not None or project is not None):
            raise StoreError("unassign_workspace cannot be combined with workspace or project")
        if scope is not None and not schema.is_valid_scope(scope):
            raise StoreError(f"invalid scope: {scope!r}")
        if access is not None:
            access.require("memory:write")
        if unassign_workspace:
            workspace = None
            project = None
        elif workspace is not None or project is not None:
            self.resolve_workspace_input(workspace, project)
        add = [t.strip() for t in (add_tags or []) if (t or "").strip()]
        remove = {(t or "").strip() for t in (remove_tags or []) if (t or "").strip()}
        updated: List[str] = []
        errors: List[Dict[str, str]] = []
        for mid in memory_ids:
            try:
                doc = self._require(mid)
            except NotFound:
                errors.append({"id": mid, "error": "not found"})
                continue
            if owner is not None and (doc.get("owner") or None) != owner:
                errors.append({"id": mid, "error": "forbidden"})
                continue
            try:
                self._assert_access(access, doc, operation_scope="memory:write")
            except AccessDenied as exc:
                errors.append({"id": mid, "error": str(exc)})
                continue
            tags = [t for t in (doc.get("tags") or []) if t not in remove]
            for t in add:
                if t not in tags:
                    tags.append(t)
            try:
                self.update(
                    mid,
                    tags=tags,
                    scope=scope,
                    project=project,
                    workspace=workspace,
                    unassign_workspace=unassign_workspace,
                    access=access,
                )
                updated.append(mid)
            except (AccessDenied, Conflict, StoreError) as exc:
                errors.append({"id": mid, "error": str(exc)})
        return {"updated": updated, "errors": errors, "count": len(updated)}

    # ── History (versions) ───────────────────────────────────────────
    def _snapshot(self, doc: Dict[str, Any]) -> None:
        """Save the current state of a doc to the history collection (best-effort)."""
        try:
            mid = str(doc["_id"])
            self._history.insert_one(
                {
                    "memory_id": mid,
                    "version": _doc_version(doc),
                    "metadata": doc.get("metadata") or {},
                    "workspace_slug": doc.get("workspace_slug"),
                    "organization_schema_version": doc.get("organization_schema_version", 0),
                    "tag_slugs": doc.get("tag_slugs", []),
                    "created_at": doc.get("created_at"),
                    "updated_at": doc.get("updated_at"),
                    "expires_at": doc.get("expires_at"),
                    "title": doc.get("title"),
                    "type": doc.get("type"),
                    "tags": list(doc.get("tags") or []),
                    "scope": doc.get("scope"),
                    "project": doc.get("project"),
                    "agent": doc.get("agent"),
                    "source": doc.get("source"),
                    "owner": doc.get("owner"),
                    "content": doc.get("content", ""),
                    "r2_etag": doc.get("r2_etag"),
                    "importance": doc.get("importance", "normal"),
                    "pinned": doc.get("pinned", False),
                    "saved_at": _now(),
                }
            )
        except Exception:  # noqa: BLE001 — history must never break a write
            log.warning("history: snapshot failed for %s", doc.get("_id"))

    def history(
        self, memory_id: str, *, limit: int = 20,
        access: Optional[MemoryAccessContext] = None,
    ) -> List[Dict[str, Any]]:
        """Past versions of a memory (metadata only), newest first."""
        if access is not None:
            access.require("memory:read")
            access.assert_access(self._require(memory_id))
        cursor = (
            self._history.find({"memory_id": memory_id}, {"content": 0})
            .sort("version", -1)
            .limit(max(1, min(int(limit), 200)))
        )
        return [
            {
                "version": int(d["version"]),
                "title": d.get("title"),
                "type": d.get("type"),
                "tags": list(d.get("tags") or []),
                "saved_at": d.get("saved_at"),
            }
            for d in cursor if access is None or can_access(access.identity, d)
        ]

    def get_version(
        self, memory_id: str, version: int, *,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Full snapshot of a past version (including content)."""
        if access is not None:
            access.require("memory:read")
            access.assert_access(self._require(memory_id))
        d = self._history.find_one(
            {"memory_id": memory_id, "version": int(version)}
        )
        if not d:
            raise NotFound(f"{memory_id}@v{version}")
        self._assert_access(access, d)
        return {k: v for k, v in d.items() if k != "_id"}

    def restore(
        self, memory_id: str, version: int, *,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Restore a past version as the current one (snapshots the current first)."""
        if access is not None:
            access.require("memory:write")
        snap = self.get_version(memory_id, version, access=access)
        restored = self.update(
            memory_id,
            metadata=snap.get("metadata"),
            content=snap.get("content"),
            title=snap.get("title"),
            type=snap.get("type"),
            tags=snap.get("tags"),
            scope=snap.get("scope"),
            project=snap.get("project"),
            agent=snap.get("agent"),
            source=snap.get("source"),
            importance=snap.get("importance", "normal"),
            pinned=snap.get("pinned", False),
            access=access,
        )

        self._record_lifecycle(restored, "restore")
        return restored

    # ── Links (related_ids) ──────────────────────────────────────────
    def link(
        self, memory_id: str, related_id: str, *,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Add a directed link memory_id → related_id (both must exist)."""
        if access is not None:
            access.require("memory:write")
        if memory_id == related_id:
            raise StoreError("cannot link a memory to itself")
        related_doc = self._require(related_id)
        self._assert_access(access, related_doc, operation_scope="memory:write")
        doc = self._require(memory_id)
        self._assert_access(access, doc, operation_scope="memory:write")
        ids = list(dict.fromkeys([*(doc.get("related_ids") or []), related_id]))
        return self.update(memory_id, related_ids=ids, access=access)

    def unlink(
        self, memory_id: str, related_id: str, *,
        access: Optional[MemoryAccessContext] = None,
    ) -> Dict[str, Any]:
        """Remove a link memory_id → related_id."""
        if access is not None:
            access.require("memory:write")
        doc = self._require(memory_id)
        self._assert_access(access, doc, operation_scope="memory:write")
        ids = [i for i in (doc.get("related_ids") or []) if i != related_id]
        return self.update(memory_id, related_ids=ids, access=access)

    def related(
        self,
        memory_id: str,
        *,
        include_incoming: bool = True,
        owner: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
    ) -> List[Dict[str, Any]]:
        """Previews of linked memories (outgoing links + incoming, unless disabled).

        ``owner`` and ``constraint`` scope both outgoing and incoming links so a
        restricted caller never sees memories outside its policy.
        """
        if access is not None:
            access.require("memory:read")
        doc = self._require(memory_id)
        self._assert_access(access, doc)
        ids = list(doc.get("related_ids") or [])
        evidence = self._db.record_evidence.find_one({"_id": memory_id, "created_at": doc["created_at"]})
        if evidence:
            ids.extend(mid for mid in evidence["targets"] if mid not in ids)
        if include_incoming:
            incoming: Dict[str, Any] = {"related_ids": memory_id}
            if owner is not None:
                incoming["owner"] = owner
            incoming = self._access_filter(
                incoming, access, operation_scope="memory:read", constraint=constraint
            )
            for d in self._coll.find(incoming, {"_id": 1}):
                rid = str(d["_id"])
                if rid not in ids:
                    ids.append(rid)
        out: List[Dict[str, Any]] = []
        for rid in ids:
            lookup: Dict[str, Any] = {"_id": rid}
            if owner is not None:
                lookup["owner"] = owner
            lookup = self._access_filter(
                lookup, access, operation_scope="memory:read", constraint=constraint
            )
            d = self._coll.find_one(lookup)
            if not d:
                continue
            view = schema.public_view(d)
            view.pop("content", None)
            view["snippet"] = schema.snippet(d.get("content", ""), 120)
            out.append(view)
        return out

    def graph(
        self,
        *,
        limit: int = 500,
        owner: Optional[str] = None,
        workspace: Optional[str] = None,
        status: str = "active",
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
        include_archived_workspaces: bool = False,
    ) -> Dict[str, Any]:
        """Nodes + edges (from related_ids) across memories."""
        self.ensure_indexes()
        workspace_filter, resolved_workspace, _ = self._workspace_filter(
            workspace, None, include_archived_workspaces=include_archived_workspaces
        )
        q = self._access_filter(
            _with_constraint(_build_filter(owner=owner, status=status), workspace_filter or None),
            access,
            operation_scope="memory:read",
            project=(resolved_workspace if organization.auth_enabled() else workspace),
            constraint=constraint,
        )
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, str]] = []
        cursor = self._coll.find(
            q, {"title": 1, "type": 1, "related_ids": 1}
        ).limit(max(1, min(int(limit), 2000)))
        for d in cursor:
            mid = str(d["_id"])
            nodes.append({"id": mid, "title": d.get("title"), "type": d.get("type")})
            for rid in d.get("related_ids") or []:
                edges.append({"from": mid, "to": rid})
        node_ids = {n["id"] for n in nodes}
        edges = [e for e in edges if e["to"] in node_ids]
        return {"nodes": nodes, "edges": edges}

    # ── List / stats ─────────────────────────────────────────────────
    def list(
        self,
        *,
        tags: Optional[List[str]] = None,
        tag_match: str = "any",
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        type: Optional[str] = None,
        agent: Optional[str] = None,
        since: Optional[datetime] = None,
        limit: int = 50,
        skip: int = 0,
        after: Optional[str] = None,
        current_only: bool = False,
        owner: Optional[str] = None,
        status: str = "active",
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
        include_archived_workspaces: bool = False,
    ) -> List[Dict[str, Any]]:
        """Filtered listing (no full-text). Returns previews.

        ``skip`` enables offset pagination; ``after`` is a cursor from a prior
        page (``created_at`` + id), preferred for large sets.
        """
        self.ensure_indexes()
        workspace_filter, resolved_workspace, _ = self._workspace_filter(
            workspace, project, include_archived_workspaces=include_archived_workspaces
        )
        base_filter = _build_filter(
            tags=tags, tag_match=tag_match, scope=scope, type=type, agent=agent,
            since=since, owner=owner, status=status,
        )
        filt = self._access_filter(
            _with_constraint(base_filter, workspace_filter or None),
            access,
            operation_scope="memory:read",
            project=(resolved_workspace if organization.auth_enabled() else (project or workspace)),
            scope=scope,
            tags=tags,
            constraint=constraint,
        )
        if current_only:
            filt = self._current_filter(filt)
        cursor_filt = _cursor_filter(after)
        if cursor_filt:
            filt = {"$and": [filt, cursor_filt]} if filt else cursor_filt
        limit_n = max(1, min(int(limit), 500))
        skip_n = max(0, int(skip)) if not after else 0
        cursor = (
            self._coll.find(filt, {"embedding": 0})
            .sort([("created_at", -1), ("_id", -1)])
            .skip(skip_n)
            .limit(limit_n)
        )
        out: List[Dict[str, Any]] = []
        for doc in cursor:
            view = schema.public_view(doc)
            view.pop("content", None)
            view["snippet"] = schema.snippet(doc.get("content", ""), 120)
            out.append(view)
        return out

    def stats(
        self,
        *,
        owner: Optional[str] = None,
        workspace: Optional[str] = None,
        constraint: Optional[Dict[str, Any]] = None,
        access: Optional[MemoryAccessContext] = None,
        include_archived_workspaces: bool = False,
    ) -> Dict[str, Any]:
        """Aggregate counts for the dashboard (owner + token scoped).

        ``total`` remains the active count. ``active`` / ``archived`` are
        separate; mix charts use active rows. ``created_by_day`` includes
        every lifecycle over the last 30 days.
        """
        scoped: Dict[str, Any] = {}
        if owner is not None:
            scoped["owner"] = owner
        scoped = _with_constraint(scoped, constraint)
        workspace_filter, resolved_workspace, _ = self._workspace_filter(
            workspace, None, include_archived_workspaces=include_archived_workspaces
        )
        scoped = _with_constraint(scoped, workspace_filter or None)
        scoped = self._access_filter(
            scoped, access, operation_scope="memory:read",
            project=(resolved_workspace if organization.auth_enabled() else workspace),
        )
        match_active = _with_constraint({"archived_at": None}, scoped or None)
        match_archived = _with_constraint(
            {"archived_at": {"$ne": None}}, scoped or None
        )
        active = self._coll.count_documents(match_active)
        archived = self._coll.count_documents(match_archived)
        by_type = _group_counts(self._coll, "$type", match_active)
        by_scope = _group_counts(self._coll, "$scope", match_active)
        by_project = _group_counts(self._coll, "$project", match_active)
        by_agent = _fold_unset_counts(_group_counts(self._coll, "$agent", match_active))
        created_by_day = _created_by_day(self._coll, scoped, days=30)
        return {
            "total": active,
            "active": active,
            "archived": archived,
            "by_type": by_type,
            "by_scope": by_scope,
            "by_project": by_project,
            "by_agent": by_agent,
            "created_by_day": created_by_day,
            "collection": self._cfg.memory_collection,
            "database": self._cfg.mongodb_db,
        }

    # ── Health ───────────────────────────────────────────────────────
    def ping(self) -> bool:
        """Lightweight Mongo connectivity check."""
        try:
            self._client.admin.command("ping")
            return True
        except Exception:  # noqa: BLE001 — any connectivity error means not reachable
            return False

    # ── Internals ────────────────────────────────────────────────────
    def _require(self, memory_id: str) -> Dict[str, Any]:
        doc = self._coll.find_one({"_id": memory_id})
        if doc is None:
            raise NotFound(memory_id)
        return doc


def _created_by_day(
    coll, match: Optional[Dict[str, Any]], days: int = 30
) -> List[Dict[str, Any]]:
    """Daily create counts for the last ``days`` calendar days (UTC).

    Prefer ``$dateToString`` grouping; fall back to a projected scan so
    mongomock and mixed ``created_at`` encodings still produce a series.
    """
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=days - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    iso_start = start.strftime("%Y-%m-%d")
    created_clause: Dict[str, Any] = {
        "$or": [
            {"created_at": {"$gte": start}},
            {"created_at": {"$gte": iso_start}},
        ]
    }
    if match:
        filt: Dict[str, Any] = {"$and": [dict(match), created_clause]}
    else:
        filt = created_clause

    def _day_key(dt: Any) -> Optional[str]:
        if dt is None:
            return None
        if isinstance(dt, datetime):
            if dt.tzinfo is None:
                return dt.strftime("%Y-%m-%d")
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        return str(dt)[:10] or None

    raw: Dict[str, int] = {}
    try:
        pipeline: List[Dict[str, Any]] = [
            {"$match": filt},
            {
                "$group": {
                    "_id": {
                        "$dateToString": {
                            "format": "%Y-%m-%d",
                            "date": "$created_at",
                        }
                    },
                    "n": {"$sum": 1},
                }
            },
        ]
        for g in coll.aggregate(pipeline):
            key = g.get("_id")
            if key:
                raw[str(key)[:10]] = int(g["n"])
    except Exception:  # noqa: BLE001 — mongomock / older servers
        raw = {}

    probe: List[str] = [
        (start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)
    ]
    aligned = sum(int(raw.get(day, 0)) for day in probe)
    if aligned == 0:
        raw = {}
        scan = dict(match) if match else {}
        for d in coll.find(scan, {"created_at": 1}):
            key = _day_key(d.get("created_at"))
            if not key or key < iso_start:
                continue
            raw[key] = raw.get(key, 0) + 1

    out: List[Dict[str, Any]] = []
    for day in probe:
        out.append({"day": day, "n": int(raw.get(day, 0))})
    return out


def _fold_unset_counts(counts: Dict[str, int]) -> Dict[str, int]:
    """Merge empty / null group keys into ``unset``."""
    out = dict(counts)
    extra = 0
    for key in ("null", "", "None"):
        extra += int(out.pop(key, 0) or 0)
    if extra:
        out["unset"] = int(out.get("unset", 0) or 0) + extra
    return out


def _group_counts(
    coll, key_expr: str, match: Optional[Dict[str, Any]] = None
) -> Dict[str, int]:
    """Run an $group aggregate; return {value: count}."""
    try:
        pipeline: List[Dict[str, Any]] = []
        if match:
            pipeline.append({"$match": match})
        pipeline.append({"$group": {"_id": key_expr, "n": {"$sum": 1}}})
        cursor = coll.aggregate(pipeline)
        return {
            (str(g["_id"]) if g["_id"] is not None else "null"): g["n"] for g in cursor
        }
    except Exception:  # noqa: BLE001 — best-effort stats aggregation
        return {}


def _with_constraint(
    filt: Dict[str, Any], constraint: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """AND a token allowlist (or other extra match) onto a filter."""
    if not constraint:
        return filt
    if not filt:
        return dict(constraint)
    return {"$and": [filt, dict(constraint)]}


def _build_filter(
    *,
    tags: Optional[List[str]] = None,
    tag_match: str = "any",
    scope: Optional[str] = None,
    project: Optional[str] = None,
    type: Optional[str] = None,
    agent: Optional[str] = None,
    since: Optional[datetime] = None,
    owner: Optional[str] = None,
    status: str = "active",
) -> Dict[str, Any]:
    filt: Dict[str, Any] = {}
    if tag_match not in ("any", "all"):
        raise StoreError("tag_match must be 'any' or 'all'")
    if tags:
        filt["tags"] = {"$all" if tag_match == "all" else "$in": list(tags)}
    if scope:
        filt["scope"] = scope
    if project:
        filt["project"] = project
    if type:
        filt["type"] = type
    if agent:
        filt["agent"] = agent
    if owner is not None:
        filt["owner"] = owner
    # Lifecycle: default to active only; "archived" = archived only; "all" = both.
    if status == "active":
        filt["archived_at"] = None
    elif status == "archived":
        filt["archived_at"] = {"$ne": None}
    if since is not None:
        filt["created_at"] = {"$gte": since}
    return filt


def encode_cursor(row: Dict[str, Any]) -> str:
    """Opaque cursor from a list row (created_at + id)."""
    payload = {
        "t": row.get("created_at") or row.get("updated_at") or "",
        "id": row.get("id") or "",
    }
    raw = json.dumps(payload, default=str, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _cursor_filter(after: Optional[str]) -> Optional[Dict[str, Any]]:
    """Build Mongo filter for cursor-based pagination (newer → older)."""
    if not after:
        return None
    try:
        pad = after + "=" * (-len(after) % 4)
        data = json.loads(base64.urlsafe_b64decode(pad.encode()).decode())
        t_raw = data.get("t") or ""
        mid = data.get("id") or ""
        if not mid:
            return None
        # created_at may be ISO string in cursor
        t_val: Any = t_raw
        if isinstance(t_raw, str) and t_raw:
            try:
                t_val = datetime.fromisoformat(t_raw.replace("Z", "+00:00"))
            except ValueError:
                t_val = t_raw
        return {
            "$or": [
                {"created_at": {"$lt": t_val}},
                {"created_at": t_val, "_id": {"$lt": mid}},
            ]
        }
    except Exception:  # noqa: BLE001
        return None
