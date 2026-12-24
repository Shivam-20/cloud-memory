"""API token store for LLM / machine access to the memory HTTP API.

Tokens live in the Mongo ``api_tokens`` collection (daily request counts in
``token_usage``). Only a PBKDF2 hash of the secret is stored; the plaintext
``mem_<id>_<secret>`` string is returned once at create time. A leftover
SQLite ``tokens.db`` is imported once, then renamed ``*.migrated-to-mongo``.

Scopes (ACL):
  - memory:read   — list/search/get/stats
  - memory:write  — store + update (PATCH)
  - memory:delete — delete (+ bulk-delete)
  - workspace:manage / tag:manage — manage definitions (also requires memory:read)
  - admin         — reserved; config/token admin routes require session cookie
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import time
import uuid
import base64
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import PyMongoError

from .. import mongo_db, organization, sqlite_migration
from ..mongo_db import StoreUnavailable
from ..schema import SCOPES as MEMORY_SCOPES

log = logging.getLogger(__name__)

TOKEN_DB_NAME = sqlite_migration.TOKENS_DB_NAME
TOKENS_COLLECTION = "api_tokens"
USAGE_COLLECTION = "token_usage"
# last_used_at/ip is rewritten at most this often per token (same IP).
TOUCH_INTERVAL_SEC = 60
TOKEN_PREFIX = "mem_"
MANAGEMENT_SCOPES = frozenset({"workspace:manage", "tag:manage"})
ALL_SCOPES = frozenset(
    {"memory:read", "memory:write", "memory:delete", "admin", "capture:write", *MANAGEMENT_SCOPES}
)
SCOPE_PRESETS: Dict[str, List[str]] = {
    "read": ["memory:read"],
    "write": ["memory:write"],
    "read_write": ["memory:read", "memory:write"],
    "full_memory": ["memory:read", "memory:write", "memory:delete"],
    "admin": ["memory:read", "memory:write", "memory:delete", "admin"],
    # Named agent presets (same scopes as read_write / full; names for clarity)
    "claude": ["memory:read", "memory:write"],
    "cursor": ["memory:read", "memory:write"],
    "codex": ["memory:read", "memory:write"],
    "copilot": ["memory:read", "memory:write"],
    "agent_full": ["memory:read", "memory:write", "memory:delete"],
}

AGENT_TOKEN_PRESETS = [
    {"id": "claude", "name": "claude", "preset": "claude", "label": "Claude (read+write)"},
    {"id": "cursor", "name": "cursor", "preset": "cursor", "label": "Cursor (read+write)"},
    {"id": "codex", "name": "codex", "preset": "codex", "label": "Codex (read+write)"},
    {"id": "copilot", "name": "copilot", "preset": "copilot", "label": "Copilot (read+write)"},
    {"id": "agent_full", "name": "agent", "preset": "agent_full", "label": "Any agent (full memory)"},
]

_TOKEN_PBKDF2_ITERS = 200_000
_TOKEN_CACHE_MAX = 512
_token_cache: OrderedDict = OrderedDict()


def tokens_path() -> Path:
    return sqlite_migration.tokens_db_path()


def _token_pepper() -> str:
    return (os.environ.get("MEMORY_TOKEN_PEPPER", "") or "").strip()


def _pbkdf2(secret: str, salt_b64: str, pepper: str, iters: int) -> bytes:
    """PBKDF2-HMAC-SHA256 derived key, with a small process-local cache.

    Only derived keys are cached (≤512 entries), never a plaintext secret.
    Cache is keyed by ``secret:salt:pepper`` so distinct secrets don't collide.
    """
    cache_key = f"{secret}:{salt_b64}:{pepper}"
    dk = _token_cache.get(cache_key)
    if dk is not None:
        _token_cache.move_to_end(cache_key)
        return dk
    material = f"{secret}\x00{pepper}"
    dk = hashlib.pbkdf2_hmac(
        "sha256", material.encode("utf-8"), base64.b64decode(salt_b64), iters
    )
    _token_cache[cache_key] = dk
    if len(_token_cache) > _TOKEN_CACHE_MAX:
        _token_cache.popitem(last=False)
    return dk


def _hash_secret(secret: str, salt_b64: str = "", pepper: str = "") -> str:
    """Hash a token secret with PBKDF2 + per-token salt + optional pepper.

    Returns ``pbkdf2$<iters>$<salt_b64>$<dk_b64>`` (or ``pbkdf2p$…`` when a
    pepper is configured). Reuses the in-repo KDF shape from ``web/users.py``.
    """
    pepper = pepper or _token_pepper()
    if not salt_b64:
        salt_b64 = base64.b64encode(secrets.token_bytes(16)).decode()
    iters = _TOKEN_PBKDF2_ITERS
    dk = _pbkdf2(secret, salt_b64, pepper, iters)
    scheme = "pbkdf2p" if pepper else "pbkdf2"
    return f"{scheme}${iters}${salt_b64}${base64.b64encode(dk).decode()}"


def _verify_secret(secret: str, stored: str) -> bool:
    """Constant-time verify of a secret against a stored PBKDF2 hash.

    ``pbkdf2$…`` rows were hashed with no pepper and keep verifying after a
    pepper is later configured. ``pbkdf2p$…`` rows use the current pepper, or
    ``MEMORY_TOKEN_PEPPER_PREV`` during a rotation window.
    """
    try:
        parts = (stored or "").split("$")
        if len(parts) != 4 or parts[0] not in ("pbkdf2", "pbkdf2p"):
            return False
        scheme, iters_s, salt_b64, dk_b64 = parts
        if scheme == "pbkdf2":
            pepper = ""
        else:
            pepper = _token_pepper()
        dk = _pbkdf2(secret, salt_b64, pepper, int(iters_s))
        if hmac.compare_digest(base64.b64decode(dk_b64), dk):
            return True
        if scheme == "pbkdf2p":
            prev = (os.environ.get("MEMORY_TOKEN_PEPPER_PREV", "") or "").strip()
            if prev and prev != pepper:
                dk_prev = _pbkdf2(secret, salt_b64, prev, int(iters_s))
                return hmac.compare_digest(base64.b64decode(dk_b64), dk_prev)
        return False
    except Exception:  # noqa: BLE001
        return False


def _new_id() -> str:
    return "tok_" + uuid.uuid4().hex[:16]


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def _now() -> int:
    return int(time.time())


# Legacy SHA-256 shim (kept for one-shot upgrade on first use).
def _hash_sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


_LEGACY_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_legacy_hash(stored: str) -> bool:
    """True for pre-PBKDF2 rows stored as a bare SHA-256 hex digest."""
    return bool(_LEGACY_HASH_RE.fullmatch(stored or ""))


def _utc_day(offset_days: int = 0) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + offset_days * 86400))


def normalize_scopes(scopes: Sequence[str]) -> List[str]:
    cleaned = sorted({(s or "").strip() for s in scopes if (s or "").strip()})
    bad = [s for s in cleaned if s not in ALL_SCOPES]
    if bad:
        raise ValueError(f"Unknown scopes: {', '.join(bad)}")
    if "capture:write" in cleaned and len(cleaned) != 1:
        raise ValueError("Draft-only tokens cannot have other scopes")
    if not cleaned:
        raise ValueError("At least one scope is required")
    if MANAGEMENT_SCOPES.intersection(cleaned) and "memory:read" not in cleaned:
        raise ValueError("workspace:manage and tag:manage require memory:read")
    return cleaned


MEMORY_ACCESS_VALUES = ("all", "own")
DEFAULT_MEMORY_ACCESS = "own"


def normalize_name_list(
    values: Optional[Sequence[str]], *, kind: str, allowed: Optional[Sequence[str]] = None
) -> List[str]:
    """Clean a comma-style allowlist. Empty input means unrestricted."""
    if not values:
        return []
    out: List[str] = []
    for raw in values:
        s = (raw or "").strip()
        if not s or s in out:
            continue
        if allowed is not None and s not in allowed:
            raise ValueError(f"invalid {kind}: {s}")
        if len(s) > 80:
            raise ValueError(f"{kind} too long: {s[:20]}")
        out.append(s)
    return out


WORKSPACE_ACCESS_VALUES = ("all", "selected")


def normalize_workspace_access(value: Optional[str], *, default: str = "selected") -> str:
    access = (value or default).strip().lower()
    if access not in WORKSPACE_ACCESS_VALUES:
        raise ValueError(f"workspace_access must be one of: {', '.join(WORKSPACE_ACCESS_VALUES)}")
    return access


def _new_workspace_fields(
    workspace_access: Optional[str],
    allowed_workspaces: Optional[Sequence[str]],
    allowed_projects: Optional[Sequence[str]],
) -> tuple[str, List[str], List[str]]:
    """Resolve canonical and legacy project allowlists for a new token.

    A legacy-only empty ``allowed_projects`` keeps its historic meaning (all);
    an explicit canonical ``allowed_workspaces=[]`` means selected-but-empty.
    """
    projects = normalize_name_list(allowed_projects, kind="project")
    workspaces = normalize_name_list(allowed_workspaces, kind="workspace")
    if workspace_access is None:
        if allowed_workspaces is not None:
            access = "selected"
        elif allowed_projects is not None:
            access = "selected" if projects else "all"
        else:
            access = "selected"
    else:
        access = normalize_workspace_access(workspace_access)
    if access == "all":
        return access, [], []
    if allowed_workspaces is not None and allowed_projects is not None and workspaces != projects:
        raise ValueError("allowed_workspaces conflicts with legacy allowed_projects")
    selected = workspaces if allowed_workspaces is not None else projects
    return access, selected, list(selected)


def normalize_memory_access(value: Optional[str]) -> str:
    """Validate the token's memory visibility: "all" or "own"."""
    v = (value or DEFAULT_MEMORY_ACCESS).strip().lower()
    if v not in MEMORY_ACCESS_VALUES:
        raise ValueError(
            f"memory_access must be one of: {', '.join(MEMORY_ACCESS_VALUES)}"
        )
    return v


def normalize_ips(ips: Optional[Sequence[str]]) -> List[str]:
    """Validate IPs/CIDRs; return cleaned list (may be empty = allow all)."""
    if not ips:
        return []
    out: List[str] = []
    for raw in ips:
        s = (raw or "").strip()
        if not s:
            continue
        try:
            if "/" in s:
                ipaddress.ip_network(s, strict=False)
            else:
                ipaddress.ip_address(s)
        except ValueError as exc:
            raise ValueError(f"Invalid IP/CIDR: {s}") from exc
        out.append(s)
    return out


def ip_allowed(client_ip: str, allowed: Sequence[str]) -> bool:
    if not allowed:
        return True
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for entry in allowed:
        try:
            if "/" in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            else:
                if addr == ipaddress.ip_address(entry):
                    return True
        except ValueError:
            continue
    return False


def parse_bearer(raw: str) -> Optional[tuple[str, str]]:
    """Parse ``mem_<id>_<secret>`` → (id, full_plaintext). None if malformed."""
    token = (raw or "").strip()
    if not token.startswith(TOKEN_PREFIX):
        return None
    body = token[len(TOKEN_PREFIX) :]
    # Format: tok_<hex>_<secret>
    parts = body.split("_", 2)
    if len(parts) < 3:
        return None
    # id is "tok_<hex>"
    token_id = f"{parts[0]}_{parts[1]}"
    if not parts[0] == "tok" or not parts[1] or not parts[2]:
        return None
    return token_id, token


@dataclass
class TokenRecord:
    id: str
    name: str
    token_hash: str
    token_prefix: str
    scopes: List[str]
    expires_at: Optional[int]
    created_at: int
    revoked_at: Optional[int]
    last_used_at: Optional[int]
    last_used_ip: Optional[str]
    allowed_ips: List[str]
    created_by: str
    for_user: str = ""
    capture_actor: Optional[str] = None
    memory_access: str = DEFAULT_MEMORY_ACCESS
    allowed_projects: Optional[List[str]] = None
    allowed_tags: Optional[List[str]] = None
    allowed_tag_slugs: Optional[List[str]] = None
    allowed_memory_scopes: Optional[List[str]] = None
    scope_acl: int = 0
    workspace_access: str = "all"
    allowed_workspaces: Optional[List[str]] = None

    def __post_init__(self) -> None:
        self.allowed_projects = list(self.allowed_projects or [])
        self.allowed_tags = list(self.allowed_tags or [])
        self.allowed_tag_slugs = list(self.allowed_tag_slugs or [])
        self.allowed_memory_scopes = list(self.allowed_memory_scopes or [])
        self.allowed_workspaces = list(self.allowed_workspaces or [])

    @property
    def status(self) -> str:
        if self.revoked_at:
            return "revoked"
        if self.expires_at is not None and self.expires_at < _now():
            return "expired"
        return "active"

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "token_prefix": self.token_prefix,
            "scopes": list(self.scopes),
            "expires_at": self.expires_at,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
            "last_used_at": self.last_used_at,
            "last_used_ip": self.last_used_ip,
            "allowed_ips": list(self.allowed_ips),
            "created_by": self.created_by,
            "for_user": self.for_user or "",
            "memory_access": self.memory_access,
            "allowed_projects": list(self.allowed_projects or []),
            "workspace_access": self.workspace_access,
            "allowed_workspaces": list(self.allowed_workspaces or []),
            "allowed_tags": list(self.allowed_tags or []),
            "allowed_tag_slugs": list(self.allowed_tag_slugs or []),
            "allowed_memory_scopes": list(self.allowed_memory_scopes or []),
            "scope_acl": bool(self.scope_acl),
            "status": self.status,
        }


@dataclass
class AuthIdentity:
    """Resolved caller after middleware auth."""

    kind: str  # "admin" | "user" | "token" | "oauth"
    name: str
    scopes: List[str]
    token_id: Optional[str] = None
    memory_access: str = DEFAULT_MEMORY_ACCESS
    owner_key: Optional[str] = None
    allowed_projects: Optional[List[str]] = None
    allowed_tags: Optional[List[str]] = None
    allowed_memory_scopes: Optional[List[str]] = None
    scope_acl: bool = False
    workspace_access: str = "all"
    allowed_workspaces: Optional[List[str]] = None
    allowed_tag_slugs: Optional[List[str]] = None
    permissions: Optional[List[str]] = None
    principal_id: Optional[str] = None
    capture_actor: Optional[str] = None

    def __post_init__(self) -> None:
        self.allowed_projects = list(self.allowed_projects or [])
        self.allowed_tags = list(self.allowed_tags or [])
        self.allowed_memory_scopes = list(self.allowed_memory_scopes or [])
        self.allowed_workspaces = list(self.allowed_workspaces or [])
        self.allowed_tag_slugs = list(self.allowed_tag_slugs or [])
        self.permissions = list(self.permissions or [])

    def has_scope(self, scope: str) -> bool:
        if self.kind == "admin":
            return True
        return scope in self.scopes or scope in (self.permissions or [])

    def memory_owner(self) -> Optional[str]:
        """Owner filter for memory queries, or None when the caller sees all.

        Admin sessions and "all" tokens see every memory. An "own" token is
        restricted to memories it created (``owner == token_id``).
        """
        if self.kind == "admin":
            return None
        if self.owner_key is not None:
            return self.owner_key
        if self.memory_access == "own":
            return self.token_id
        return None


def _setup(db: Any) -> None:
    tokens = db[TOKENS_COLLECTION]
    tokens.create_index("token_hash", unique=True)
    tokens.create_index("for_user")
    tokens.create_index("expires_at")
    tokens.create_index([("created_at", DESCENDING)])
    db[USAGE_COLLECTION].create_index([("token_id", 1), ("day", 1)])
    db[USAGE_COLLECTION].create_index("day")
    sqlite_migration.migrate_tokens_db(db)


def _str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def _doc_to_record(doc: Dict[str, Any]) -> TokenRecord:
    legacy_projects = _str_list(doc.get("allowed_projects"))
    raw_access = doc.get("workspace_access")
    workspace_access = (
        ("selected" if legacy_projects else "all")
        if raw_access is None
        else normalize_workspace_access(str(raw_access))
    )
    if workspace_access == "all":
        allowed_workspaces: List[str] = []
    elif "allowed_workspaces" in doc:
        allowed_workspaces = normalize_name_list(
            _str_list(doc.get("allowed_workspaces")), kind="workspace"
        )
    else:
        allowed_workspaces = normalize_name_list(legacy_projects, kind="workspace")
    # Keep the legacy field mirrored during the compatibility period.
    legacy_projects = list(allowed_workspaces)
    allowed_tags = _str_list(doc.get("allowed_tags"))
    allowed_tag_slugs = _str_list(doc.get("allowed_tag_slugs"))
    if not allowed_tag_slugs and allowed_tags:
        try:
            allowed_tag_slugs = organization.tag_slugs(allowed_tags)
        except organization.OrganizationValidationError:
            allowed_tag_slugs = ["\x00invalid-tag-acl"]
    return TokenRecord(
        id=str(doc["_id"]),
        name=doc.get("name") or "",
        token_hash=doc.get("token_hash") or "",
        token_prefix=doc.get("token_prefix") or "",
        scopes=_str_list(doc.get("scopes")),
        expires_at=doc.get("expires_at"),
        created_at=int(doc.get("created_at") or 0),
        revoked_at=doc.get("revoked_at"),
        last_used_at=doc.get("last_used_at"),
        last_used_ip=doc.get("last_used_ip"),
        allowed_ips=_str_list(doc.get("allowed_ips")),
        created_by=doc.get("created_by") or "",
        for_user=doc.get("for_user") or "",
        capture_actor=doc.get("capture_actor"),
        memory_access=doc.get("memory_access") or DEFAULT_MEMORY_ACCESS,
        allowed_projects=legacy_projects,
        allowed_tags=allowed_tags,
        allowed_tag_slugs=allowed_tag_slugs,
        allowed_memory_scopes=_str_list(doc.get("allowed_memory_scopes")),
        scope_acl=int(doc.get("scope_acl") or 0),
        workspace_access=workspace_access,
        allowed_workspaces=allowed_workspaces,
    )


def _record_to_doc(rec: TokenRecord) -> Dict[str, Any]:
    return {
        "_id": rec.id,
        "name": rec.name,
        "token_hash": rec.token_hash,
        "token_prefix": rec.token_prefix,
        "scopes": list(rec.scopes),
        "expires_at": rec.expires_at,
        "created_at": rec.created_at,
        "revoked_at": rec.revoked_at,
        "last_used_at": rec.last_used_at,
        "last_used_ip": rec.last_used_ip,
        "allowed_ips": list(rec.allowed_ips),
        "created_by": rec.created_by,
        "for_user": rec.for_user,
        "capture_actor": rec.capture_actor,
        "memory_access": rec.memory_access,
        "allowed_projects": list(rec.allowed_projects or []),
        "workspace_access": rec.workspace_access,
        "allowed_workspaces": list(rec.allowed_workspaces or []),
        "allowed_tags": list(rec.allowed_tags or []),
        "allowed_tag_slugs": list(rec.allowed_tag_slugs or []),
        "allowed_memory_scopes": list(rec.allowed_memory_scopes or []),
        "scope_acl": int(rec.scope_acl),
    }


class TokenStore:
    """Mongo-backed API token store (``api_tokens`` + ``token_usage``)."""

    def __init__(self, path: Optional[Path] = None):
        # ``path`` is ignored (kept so older tests/callers still construct).
        self._path = path or tokens_path()

    @property
    def path(self) -> Path:
        return self._path

    @staticmethod
    def _db() -> Any:
        return mongo_db.ensure_once("tokens", _setup)

    def _tokens(self) -> Any:
        return self._db()[TOKENS_COLLECTION]

    def _usage(self) -> Any:
        return self._db()[USAGE_COLLECTION]

    def create(
        self,
        *,
        name: str,
        scopes: Sequence[str],
        expires_in_days: Optional[int] = None,
        expires_at: Optional[int] = None,
        allowed_ips: Optional[Sequence[str]] = None,
        created_by: str = "admin",
        for_user: str = "",
        capture_actor: Optional[str] = None,
        memory_access: str = DEFAULT_MEMORY_ACCESS,
        allowed_projects: Optional[Sequence[str]] = None,
        workspace_access: Optional[str] = None,
        allowed_workspaces: Optional[Sequence[str]] = None,
        allowed_tags: Optional[Sequence[str]] = None,
        allowed_memory_scopes: Optional[Sequence[str]] = None,
        scope_acl: bool = False,
    ) -> tuple[TokenRecord, str]:
        """Create a token. Returns (public record, plaintext once)."""
        name = (name or "").strip()
        if not name:
            raise ValueError("name is required")
        scope_list = normalize_scopes(scopes)
        if ("capture:write" in scope_list) != bool(capture_actor):
            raise ValueError("Draft-only tokens require pairing from a signed-in account")
        ip_list = normalize_ips(allowed_ips)
        access = normalize_memory_access(memory_access)
        workspace_mode, workspace_list, project_list = _new_workspace_fields(
            workspace_access, allowed_workspaces, allowed_projects
        )
        tag_list = normalize_name_list(allowed_tags, kind="tag")
        memory_scope_list = normalize_name_list(
            allowed_memory_scopes, kind="memory scope", allowed=MEMORY_SCOPES
        )

        if expires_at is None and expires_in_days is not None:
            if expires_in_days <= 0:
                raise ValueError("expires_in_days must be positive")
            expires_at = _now() + int(expires_in_days) * 86400

        token_id = _new_id()
        secret = _new_secret()
        plaintext = f"{TOKEN_PREFIX}{token_id}_{secret}"
        thash = _hash_secret(plaintext)
        prefix = plaintext[:16] + "…"
        created = _now()

        rec = TokenRecord(
            id=token_id,
            name=name,
            token_hash=thash,
            token_prefix=prefix,
            scopes=scope_list,
            expires_at=expires_at,
            created_at=created,
            revoked_at=None,
            last_used_at=None,
            last_used_ip=None,
            allowed_ips=ip_list,
            created_by=created_by or "admin",
            for_user=(for_user or "").strip(),
            capture_actor=capture_actor,
            memory_access=access,
            allowed_projects=project_list,
            allowed_tags=tag_list,
            allowed_tag_slugs=organization.tag_slugs(tag_list),
            allowed_memory_scopes=memory_scope_list,
            scope_acl=scope_acl,
            workspace_access=workspace_mode,
            allowed_workspaces=workspace_list,
        )
        self._tokens().insert_one(_record_to_doc(rec))
        return rec, plaintext

    def list(self, *, for_user: Optional[str] = None) -> List[TokenRecord]:
        rows = self._tokens().find({}).sort([("created_at", DESCENDING), ("_id", DESCENDING)])
        out = [_doc_to_record(r) for r in rows]
        if for_user is None:
            return out
        needle = (for_user or "").strip()
        if needle == "__unassigned__":
            return [t for t in out if not (t.for_user or "").strip()]
        return [t for t in out if (t.for_user or "").strip() == needle]

    def expiring(
        self, *, days: int = 7, include_expired: bool = False
    ) -> List[TokenRecord]:
        """Active tokens expiring within ``days`` (soonest first) — for reminders."""
        now = _now()
        cutoff = now + max(0, int(days)) * 86400
        out: List[TokenRecord] = []
        for rec in self.list():
            if rec.revoked_at or rec.expires_at is None:
                continue
            if rec.expires_at > cutoff:
                continue
            if not include_expired and rec.expires_at < now:
                continue
            out.append(rec)
        return sorted(out, key=lambda r: r.expires_at or 0)

    def get(self, token_id: str) -> Optional[TokenRecord]:
        if not token_id:
            return None
        doc = self._tokens().find_one({"_id": token_id})
        return _doc_to_record(doc) if doc else None

    def revoke(self, token_id: str) -> Optional[TokenRecord]:
        doc = self._tokens().find_one_and_update(
            {"_id": token_id, "revoked_at": None},
            {"$set": {"revoked_at": _now()}},
            return_document=ReturnDocument.AFTER,
        )
        if doc:
            return _doc_to_record(doc)
        return self.get(token_id)

    def rotate(self, token_id: str) -> Optional[tuple[TokenRecord, str]]:
        """Issue a new secret for an existing token. Returns (record, plaintext once)."""
        secret = _new_secret()
        plaintext = f"{TOKEN_PREFIX}{token_id}_{secret}"
        thash = _hash_secret(plaintext)
        prefix = plaintext[:16] + "…"
        doc = self._tokens().find_one_and_update(
            {"_id": token_id},
            {"$set": {"token_hash": thash, "token_prefix": prefix, "revoked_at": None}},
            return_document=ReturnDocument.AFTER,
        )
        if not doc:
            return None
        return _doc_to_record(doc), plaintext

    def delete(self, token_id: str) -> bool:
        return self._tokens().delete_one({"_id": token_id}).deleted_count > 0

    def update(
        self,
        token_id: str,
        *,
        name: Optional[str] = None,
        scopes: Optional[Sequence[str]] = None,
        expires_at: Optional[int] = None,
        clear_expiry: bool = False,
        allowed_ips: Optional[Sequence[str]] = None,
        unrevoke: bool = False,
        memory_access: Optional[str] = None,
        allowed_projects: Optional[Sequence[str]] = None,
        workspace_access: Optional[str] = None,
        allowed_workspaces: Optional[Sequence[str]] = None,
        allowed_tags: Optional[Sequence[str]] = None,
        allowed_memory_scopes: Optional[Sequence[str]] = None,
        scope_acl: Optional[bool] = None,
    ) -> Optional[TokenRecord]:
        rec = self.get(token_id)
        if not rec:
            return None
        if name is not None:
            name = name.strip()
            if not name:
                raise ValueError("name cannot be empty")
            rec.name = name
        if scopes is not None:
            updated = normalize_scopes(scopes)
            if ("capture:write" in updated) != ("capture:write" in rec.scopes):
                raise ValueError("Create a new token to change draft-only status")
            rec.scopes = updated
        if memory_access is not None:
            rec.memory_access = normalize_memory_access(memory_access)
        if workspace_access is not None or allowed_workspaces is not None or allowed_projects is not None:
            legacy_projects = (
                normalize_name_list(allowed_projects, kind="project")
                if allowed_projects is not None else None
            )
            canonical_workspaces = (
                normalize_name_list(allowed_workspaces, kind="workspace")
                if allowed_workspaces is not None else None
            )
            if workspace_access is not None:
                rec.workspace_access = normalize_workspace_access(
                    workspace_access, default=rec.workspace_access
                )
            elif canonical_workspaces is not None:
                rec.workspace_access = "selected"
            elif legacy_projects is not None:
                rec.workspace_access = "selected" if legacy_projects else "all"
            if rec.workspace_access == "all":
                rec.allowed_workspaces = []
                rec.allowed_projects = []
            else:
                if (
                    canonical_workspaces is not None and legacy_projects is not None
                    and canonical_workspaces != legacy_projects
                ):
                    raise ValueError("allowed_workspaces conflicts with legacy allowed_projects")
                if canonical_workspaces is not None:
                    rec.allowed_workspaces = canonical_workspaces
                elif legacy_projects is not None:
                    rec.allowed_workspaces = legacy_projects
                rec.allowed_projects = list(rec.allowed_workspaces or [])
        if scope_acl is not None:
            rec.scope_acl = 1 if scope_acl else 0
        if clear_expiry:
            rec.expires_at = None
        elif expires_at is not None:
            rec.expires_at = int(expires_at)
        if allowed_ips is not None:
            rec.allowed_ips = normalize_ips(allowed_ips)
        if allowed_projects is not None:
            rec.allowed_projects = normalize_name_list(allowed_projects, kind="project")
        if allowed_tags is not None:
            rec.allowed_tags = normalize_name_list(allowed_tags, kind="tag")
            rec.allowed_tag_slugs = organization.tag_slugs(rec.allowed_tags)
        if allowed_memory_scopes is not None:
            rec.allowed_memory_scopes = normalize_name_list(
                allowed_memory_scopes, kind="memory scope", allowed=MEMORY_SCOPES
            )
        if unrevoke:
            rec.revoked_at = None

        doc = self._tokens().find_one_and_update(
            {"_id": token_id},
            {
                "$set": {
                    "name": rec.name,
                    "scopes": list(rec.scopes),
                    "expires_at": rec.expires_at,
                    "allowed_ips": list(rec.allowed_ips),
                    "revoked_at": rec.revoked_at,
                    "memory_access": rec.memory_access,
                    "workspace_access": rec.workspace_access,
                    "allowed_workspaces": list(rec.allowed_workspaces or []),
                    "scope_acl": int(rec.scope_acl),
                    "allowed_projects": list(rec.allowed_projects or []),
                    "allowed_tags": list(rec.allowed_tags or []),
                    "allowed_tag_slugs": list(rec.allowed_tag_slugs or []),
                    "allowed_memory_scopes": list(rec.allowed_memory_scopes or []),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return _doc_to_record(doc) if doc else None

    def verify(self, plaintext: str, client_ip: str = "") -> Optional[TokenRecord]:
        """Verify a bearer token string. Updates last_used on success.

        Fails closed (``None``) when Mongo is unavailable.
        """
        parsed = parse_bearer(plaintext)
        if not parsed:
            return None
        token_id, full = parsed
        try:
            rec = self.get(token_id)
        except (StoreUnavailable, PyMongoError):
            log.warning("token verify: token store unavailable", exc_info=True)
            return None
        if not rec:
            return None
        if rec.status != "active":
            return None
        if _is_legacy_hash(rec.token_hash):
            # Pre-PBKDF2 row: verify exactly as before, and lazily rewrite the
            # stored hash (the plaintext is in hand only on a successful use).
            if not hmac.compare_digest(_hash_sha256(full), rec.token_hash):
                return None
            self._upgrade_hash(token_id, full)
        elif not _verify_secret(full, rec.token_hash):
            return None
        if not ip_allowed(client_ip or "0.0.0.0", rec.allowed_ips):
            return None
        self.touch(token_id, client_ip)
        rec.last_used_at = _now()
        rec.last_used_ip = client_ip or None
        return rec

    def _upgrade_hash(self, token_id: str, plaintext: str) -> None:
        self._tokens().update_one(
            {"_id": token_id}, {"$set": {"token_hash": _hash_secret(plaintext)}}
        )

    def touch(self, token_id: str, client_ip: str = "") -> None:
        now = _now()
        ip = client_ip or None
        day = _utc_day()
        try:
            self._tokens().update_one(
                {
                    "_id": token_id,
                    "$or": [
                        {"last_used_at": None},
                        {"last_used_at": {"$lt": now - TOUCH_INTERVAL_SEC}},
                        {"last_used_ip": {"$ne": ip}},
                    ],
                },
                {"$set": {"last_used_at": now, "last_used_ip": ip}},
            )
            self._usage().update_one(
                {"_id": f"{token_id}:{day}"},
                {"$inc": {"requests": 1}, "$setOnInsert": {"token_id": token_id, "day": day}},
                upsert=True,
            )
        except (StoreUnavailable, PyMongoError):
            log.debug("token touch failed (best-effort)", exc_info=True)

    def usage_totals(self, *, days: int = 30) -> Dict[str, int]:
        """Request counts per token over the last N days."""
        since = _utc_day(-max(1, int(days)))
        try:
            rows = self._usage().aggregate(
                [
                    {"$match": {"day": {"$gte": since}}},
                    {"$group": {"_id": "$token_id", "n": {"$sum": "$requests"}}},
                ]
            )
            return {str(r["_id"]): int(r.get("n") or 0) for r in rows}
        except (StoreUnavailable, PyMongoError):
            return {}

    def usage_series(self, token_id: str, *, days: int = 30) -> List[Dict[str, Any]]:
        """Daily request counts for one token (oldest first)."""
        since = _utc_day(-max(1, int(days)))
        try:
            rows = self._usage().find(
                {"token_id": token_id, "day": {"$gte": since}}
            ).sort("day", 1)
            return [{"day": r["day"], "requests": int(r.get("requests") or 0)} for r in rows]
        except (StoreUnavailable, PyMongoError):
            return []


def client_ip_from_request(request: Any) -> str:
    """Extract client IP; honour X-Forwarded-For only when MEMORY_TRUST_PROXY=1."""
    trust = (os.environ.get("MEMORY_TRUST_PROXY", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if trust:
        xff = request.headers.get("x-forwarded-for") or request.headers.get(
            "X-Forwarded-For"
        )
        if xff:
            return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return ""
