"""API token store for LLM / machine access to the memory HTTP API.

Tokens live in ``~/.config/memory/tokens.db`` (SQLite, mode 0600). Only a
SHA-256 hash of the secret is stored; the plaintext ``mem_<id>_<secret>``
string is returned once at create time.

Scopes (ACL):
  - memory:read   — list/search/get/stats
  - memory:write  — store + update (PATCH)
  - memory:delete — delete (+ bulk-delete)
  - admin         — reserved; config/token admin routes require session cookie
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
import base64
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..config import config_dir
from ..schema import SCOPES as MEMORY_SCOPES

TOKEN_DB_NAME = "tokens.db"
TOKEN_PREFIX = "mem_"
ALL_SCOPES = frozenset(
    {"memory:read", "memory:write", "memory:delete", "admin"}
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
    return config_dir() / TOKEN_DB_NAME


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
    if not cleaned:
        raise ValueError("At least one scope is required")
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
    memory_access: str = DEFAULT_MEMORY_ACCESS
    allowed_projects: Optional[List[str]] = None
    allowed_tags: Optional[List[str]] = None
    allowed_memory_scopes: Optional[List[str]] = None
    scope_acl: int = 0

    def __post_init__(self) -> None:
        self.allowed_projects = list(self.allowed_projects or [])
        self.allowed_tags = list(self.allowed_tags or [])
        self.allowed_memory_scopes = list(self.allowed_memory_scopes or [])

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
            "allowed_tags": list(self.allowed_tags or []),
            "allowed_memory_scopes": list(self.allowed_memory_scopes or []),
            "scope_acl": bool(self.scope_acl),
            "status": self.status,
        }


@dataclass
class AuthIdentity:
    """Resolved caller after middleware auth."""

    kind: str  # "admin" | "token"
    name: str
    scopes: List[str]
    token_id: Optional[str] = None
    memory_access: str = DEFAULT_MEMORY_ACCESS
    owner_key: Optional[str] = None
    allowed_projects: Optional[List[str]] = None
    allowed_tags: Optional[List[str]] = None
    allowed_memory_scopes: Optional[List[str]] = None
    scope_acl: bool = False

    def __post_init__(self) -> None:
        self.allowed_projects = list(self.allowed_projects or [])
        self.allowed_tags = list(self.allowed_tags or [])
        self.allowed_memory_scopes = list(self.allowed_memory_scopes or [])

    def has_scope(self, scope: str) -> bool:
        if self.kind == "admin":
            return True
        return scope in self.scopes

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


class TokenStore:
    """SQLite-backed API token store."""

    def __init__(self, path: Optional[Path] = None):
        self._path = path or tokens_path()

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._path.parent.chmod(0o700)
        except OSError:
            pass
        conn = sqlite3.connect(str(self._path))
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS api_tokens (
              id TEXT PRIMARY KEY,
              name TEXT NOT NULL,
              token_hash TEXT NOT NULL,
              token_prefix TEXT NOT NULL,
              scopes TEXT NOT NULL,
              expires_at INTEGER,
              created_at INTEGER NOT NULL,
              revoked_at INTEGER,
              last_used_at INTEGER,
              last_used_ip TEXT,
              allowed_ips TEXT,
              created_by TEXT NOT NULL,
              memory_access TEXT NOT NULL DEFAULT 'own',
              scope_acl INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # Migration: add memory_access to pre-existing token DBs.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(api_tokens)")}
        if "memory_access" not in cols:
            conn.execute(
                "ALTER TABLE api_tokens ADD COLUMN memory_access TEXT NOT NULL DEFAULT 'all'"
            )
        for col in ("allowed_projects", "allowed_tags", "allowed_memory_scopes"):
            if col not in cols:
                conn.execute(
                    f"ALTER TABLE api_tokens ADD COLUMN {col} TEXT NOT NULL DEFAULT '[]'"
                )
        if "scope_acl" not in cols:
            conn.execute(
                "ALTER TABLE api_tokens ADD COLUMN scope_acl INTEGER NOT NULL DEFAULT 0"
            )
        if "for_user" not in cols:
            conn.execute(
                "ALTER TABLE api_tokens ADD COLUMN for_user TEXT NOT NULL DEFAULT ''"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_api_tokens_hash ON api_tokens(token_hash)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS token_usage (
              token_id TEXT NOT NULL,
              day TEXT NOT NULL,
              requests INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (token_id, day)
            )
            """
        )
        return conn

    def _json_str_list(self, row: sqlite3.Row, key: str) -> List[str]:
        if key not in row.keys() or not row[key]:
            return []
        try:
            data = json.loads(row[key])
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [str(item) for item in data if isinstance(item, str) and str(item).strip()]

    def _row_to_record(self, row: sqlite3.Row) -> TokenRecord:
        scopes = json.loads(row["scopes"] or "[]")
        allowed = json.loads(row["allowed_ips"] or "[]") if row["allowed_ips"] else []
        return TokenRecord(
            id=row["id"],
            name=row["name"],
            token_hash=row["token_hash"],
            token_prefix=row["token_prefix"],
            scopes=list(scopes),
            expires_at=row["expires_at"],
            created_at=row["created_at"],
            revoked_at=row["revoked_at"],
            last_used_at=row["last_used_at"],
            last_used_ip=row["last_used_ip"],
            allowed_ips=list(allowed or []),
            created_by=row["created_by"] or "",
            for_user=(row["for_user"] if "for_user" in row.keys() else "") or "",
            memory_access=(
                (row["memory_access"] if "memory_access" in row.keys() else None)
                or DEFAULT_MEMORY_ACCESS
            ),
            allowed_projects=self._json_str_list(row, "allowed_projects"),
            allowed_tags=self._json_str_list(row, "allowed_tags"),
            allowed_memory_scopes=self._json_str_list(row, "allowed_memory_scopes"),
            scope_acl=int(row["scope_acl"]),
        )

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
        memory_access: str = DEFAULT_MEMORY_ACCESS,
        allowed_projects: Optional[Sequence[str]] = None,
        allowed_tags: Optional[Sequence[str]] = None,
        allowed_memory_scopes: Optional[Sequence[str]] = None,
        scope_acl: bool = False,
    ) -> tuple[TokenRecord, str]:
        """Create a token. Returns (public record, plaintext once)."""
        name = (name or "").strip()
        if not name:
            raise ValueError("name is required")
        scope_list = normalize_scopes(scopes)
        ip_list = normalize_ips(allowed_ips)
        access = normalize_memory_access(memory_access)
        project_list = normalize_name_list(allowed_projects, kind="project")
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
            memory_access=access,
            allowed_projects=project_list,
            allowed_tags=tag_list,
            allowed_memory_scopes=memory_scope_list,
            scope_acl=scope_acl,
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO api_tokens (
                  id, name, token_hash, token_prefix, scopes, expires_at,
                  created_at, revoked_at, last_used_at, last_used_ip,
                  allowed_ips, created_by, for_user, memory_access,
                  allowed_projects, allowed_tags, allowed_memory_scopes, scope_acl
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.id,
                    rec.name,
                    rec.token_hash,
                    rec.token_prefix,
                    json.dumps(rec.scopes),
                    rec.expires_at,
                    rec.created_at,
                    json.dumps(rec.allowed_ips),
                    rec.created_by,
                    rec.for_user,
                    rec.memory_access,
                    json.dumps(rec.allowed_projects),
                    json.dumps(rec.allowed_tags),
                    json.dumps(rec.allowed_memory_scopes),
                    int(rec.scope_acl),
                ),
            )
        try:
            self._path.chmod(0o600)
        except OSError:
            pass
        return rec, plaintext

    def list(self, *, for_user: Optional[str] = None) -> List[TokenRecord]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM api_tokens ORDER BY created_at DESC"
            ).fetchall()
        out = [self._row_to_record(r) for r in rows]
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
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM api_tokens WHERE id = ?", (token_id,)
            ).fetchone()
        return self._row_to_record(row) if row else None

    def revoke(self, token_id: str) -> Optional[TokenRecord]:
        rec = self.get(token_id)
        if not rec:
            return None
        if rec.revoked_at:
            return rec
        ts = _now()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE api_tokens SET revoked_at = ? WHERE id = ?",
                (ts, token_id),
            )
        rec.revoked_at = ts
        return rec

    def rotate(self, token_id: str) -> Optional[tuple[TokenRecord, str]]:
        """Issue a new secret for an existing token. Returns (record, plaintext once)."""
        rec = self.get(token_id)
        if not rec:
            return None
        secret = _new_secret()
        plaintext = f"{TOKEN_PREFIX}{token_id}_{secret}"
        thash = _hash_secret(plaintext)
        prefix = plaintext[:16] + "…"
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE api_tokens SET
                  token_hash = ?, token_prefix = ?, revoked_at = NULL
                WHERE id = ?
                """,
                (thash, prefix, token_id),
            )
        rec.token_hash = thash
        rec.token_prefix = prefix
        rec.revoked_at = None
        return rec, plaintext

    def delete(self, token_id: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
            return cur.rowcount > 0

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
            rec.scopes = normalize_scopes(scopes)
        if memory_access is not None:
            rec.memory_access = normalize_memory_access(memory_access)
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
        if allowed_memory_scopes is not None:
            rec.allowed_memory_scopes = normalize_name_list(
                allowed_memory_scopes, kind="memory scope", allowed=MEMORY_SCOPES
            )
        if unrevoke:
            rec.revoked_at = None

        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE api_tokens SET
                  name = ?, scopes = ?, expires_at = ?,
                  allowed_ips = ?, revoked_at = ?, memory_access = ?,
                  scope_acl = ?,
                  allowed_projects = ?, allowed_tags = ?, allowed_memory_scopes = ?
                WHERE id = ?
                """,
                (
                    rec.name,
                    json.dumps(rec.scopes),
                    rec.expires_at,
                    json.dumps(rec.allowed_ips),
                    rec.revoked_at,
                    rec.memory_access,
                    rec.scope_acl,
                    json.dumps(rec.allowed_projects),
                    json.dumps(rec.allowed_tags),
                    json.dumps(rec.allowed_memory_scopes),
                    token_id,
                ),
            )
        return rec

    def verify(self, plaintext: str, client_ip: str = "") -> Optional[TokenRecord]:
        """Verify a bearer token string. Updates last_used on success."""
        parsed = parse_bearer(plaintext)
        if not parsed:
            return None
        token_id, full = parsed
        rec = self.get(token_id)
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
        thash = _hash_secret(plaintext)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE api_tokens SET token_hash = ? WHERE id = ?",
                (thash, token_id),
            )

    def touch(self, token_id: str, client_ip: str = "") -> None:
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "UPDATE api_tokens SET last_used_at = ?, last_used_ip = ? WHERE id = ?",
                    (_now(), client_ip or None, token_id),
                )
                conn.execute(
                    """
                    INSERT INTO token_usage (token_id, day, requests) VALUES (?, ?, 1)
                    ON CONFLICT(token_id, day) DO UPDATE SET requests = requests + 1
                    """,
                    (token_id, _utc_day()),
                )
        except sqlite3.Error:
            pass  # best-effort

    def usage_totals(self, *, days: int = 30) -> Dict[str, int]:
        """Request counts per token over the last N days."""
        since = _utc_day(-max(1, int(days)))
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT token_id, SUM(requests) AS n FROM token_usage "
                    "WHERE day >= ? GROUP BY token_id",
                    (since,),
                ).fetchall()
        except sqlite3.Error:
            return {}
        return {r["token_id"]: int(r["n"] or 0) for r in rows}

    def usage_series(self, token_id: str, *, days: int = 30) -> List[Dict[str, Any]]:
        """Daily request counts for one token (oldest first)."""
        since = _utc_day(-max(1, int(days)))
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT day, requests FROM token_usage "
                    "WHERE token_id = ? AND day >= ? ORDER BY day",
                    (token_id, since),
                ).fetchall()
        except sqlite3.Error:
            return []
        return [{"day": r["day"], "requests": int(r["requests"])} for r in rows]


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
