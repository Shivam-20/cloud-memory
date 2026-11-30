"""SQLite store for the built-in OAuth 2.1 authorization server.

Only SHA-256 hashes of codes and tokens are persisted. The database lives next
to the other memory state in ``~/.config/memory`` (0700 dir, 0600 file).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ..config import config_dir

OAUTH_DB_NAME = "oauth.db"
ACCESS_PREFIX = "moa_"
REFRESH_PREFIX = "mor_"
CODE_PREFIX = "moc_"

DEFAULT_ACCESS_TTL = 3600
DEFAULT_REFRESH_TTL = 60 * 60 * 24 * 30
DEFAULT_CODE_TTL = 60
STALE_CLIENT_MAX_AGE_SEC = 60 * 60 * 24 * 30


def oauth_path() -> Path:
    return config_dir() / OAUTH_DB_NAME


def _hash(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def _random(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def pkce_challenge(verifier: str) -> str:
    """S256 challenge for a PKCE verifier (RFC 7636)."""
    return _b64url(hashlib.sha256((verifier or "").encode("utf-8")).digest())


def _now() -> int:
    return int(time.time())


def _json_list(value: Optional[str]) -> List[str]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


@dataclass
class OAuthClient:
    client_id: str
    name: str
    redirect_uris: List[str]
    scopes: List[str]
    created_at: int
    revoked_at: Optional[int] = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


@dataclass
class OAuthCode:
    client_id: str
    subject: str
    scopes: List[str]
    resource: str
    redirect_uri: str
    challenge: str
    expires_at: int
    source_token_id: Optional[str] = None
    memory_access: str = "all"
    allowed_projects: List[str] = field(default_factory=list)
    allowed_tags: List[str] = field(default_factory=list)
    allowed_memory_scopes: List[str] = field(default_factory=list)


@dataclass
class OAuthToken:
    token_hash: str
    kind: str
    subject: str
    client_id: str
    scopes: List[str]
    resource: str
    expires_at: int
    revoked_at: Optional[int]
    family_id: str
    source_token_id: Optional[str] = None
    memory_access: str = "all"
    allowed_projects: List[str] = field(default_factory=list)
    allowed_tags: List[str] = field(default_factory=list)
    allowed_memory_scopes: List[str] = field(default_factory=list)


_CODE_EXTRA = {
    "source_token_id": "TEXT",
    "memory_access": "TEXT NOT NULL DEFAULT 'all'",
    "allowed_projects": "TEXT",
    "allowed_tags": "TEXT",
    "allowed_memory_scopes": "TEXT",
}

_TOKEN_EXTRA = {
    "source_token_id": "TEXT",
    "memory_access": "TEXT NOT NULL DEFAULT 'all'",
    "allowed_projects": "TEXT",
    "allowed_tags": "TEXT",
    "allowed_memory_scopes": "TEXT",
}


def _ensure_columns(
    conn: sqlite3.Connection, table: str, columns: Dict[str, str]
) -> None:
    """Add nullable/defaulted columns to pre-existing SQLite tables."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, decl in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


class OAuthTokenStore:
    """SQLite-backed clients, one-time codes and hashed access/refresh tokens."""

    def __init__(self, path: Optional[Path] = None):
        self._path = path or oauth_path()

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
            """CREATE TABLE IF NOT EXISTS oauth_clients (
              client_id TEXT PRIMARY KEY,
              name TEXT NOT NULL,
              redirect_uris TEXT NOT NULL,
              scopes TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              revoked_at INTEGER
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS oauth_codes (
              code_hash TEXT PRIMARY KEY,
              client_id TEXT NOT NULL,
              subject TEXT NOT NULL,
              scopes TEXT NOT NULL,
              resource TEXT NOT NULL,
              redirect_uri TEXT NOT NULL,
              challenge TEXT NOT NULL,
              expires_at INTEGER NOT NULL,
              used_at INTEGER,
              source_token_id TEXT,
              memory_access TEXT NOT NULL DEFAULT 'all',
              allowed_projects TEXT,
              allowed_tags TEXT,
              allowed_memory_scopes TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS oauth_tokens (
              token_hash TEXT PRIMARY KEY,
              family_id TEXT NOT NULL,
              kind TEXT NOT NULL,
              subject TEXT NOT NULL,
              client_id TEXT NOT NULL,
              scopes TEXT NOT NULL,
              resource TEXT NOT NULL,
              expires_at INTEGER NOT NULL,
              revoked_at INTEGER,
              created_at INTEGER NOT NULL,
              last_used_at INTEGER,
              source_token_id TEXT,
              memory_access TEXT NOT NULL DEFAULT 'all',
              allowed_projects TEXT,
              allowed_tags TEXT,
              allowed_memory_scopes TEXT
            )"""
        )
        _ensure_columns(conn, "oauth_codes", _CODE_EXTRA)
        _ensure_columns(conn, "oauth_tokens", _TOKEN_EXTRA)
        conn.execute(
            """CREATE TABLE IF NOT EXISTS oauth_consents (
              subject TEXT NOT NULL,
              client_id TEXT NOT NULL,
              scopes TEXT NOT NULL,
              updated_at INTEGER NOT NULL,
              PRIMARY KEY (subject, client_id)
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_tokens_family ON oauth_tokens(family_id)")
        try:
            self._path.chmod(0o600)
        except OSError:
            pass
        return conn

    # ── clients ────────────────────────────────────────────────────────
    def register_client(
        self, name: str, redirect_uris: Sequence[str], scopes: Sequence[str]
    ) -> OAuthClient:
        client = OAuthClient(
            client_id="mcpc_" + secrets.token_urlsafe(16),
            name=(name or "MCP client").strip()[:120],
            redirect_uris=list(dict.fromkeys(redirect_uris)),
            scopes=list(dict.fromkeys(scopes)),
            created_at=_now(),
        )
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO oauth_clients VALUES (?,?,?,?,?,NULL)",
                (
                    client.client_id,
                    client.name,
                    json.dumps(client.redirect_uris),
                    json.dumps(client.scopes),
                    client.created_at,
                ),
            )
            conn.commit()
        return client

    def sweep_stale_clients(self, max_age_sec: int = STALE_CLIENT_MAX_AGE_SEC) -> int:
        """Delete clients older than max_age_sec that never issued a token or
        earned consent — dead registration spam, not real users."""
        cutoff = int(time.time()) - max_age_sec
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """SELECT c.client_id FROM oauth_clients c
                   WHERE c.revoked_at IS NULL AND c.created_at < ?
                     AND NOT EXISTS (
                       SELECT 1 FROM oauth_tokens t WHERE t.client_id = c.client_id
                     )
                     AND NOT EXISTS (
                       SELECT 1 FROM oauth_consents s WHERE s.client_id = c.client_id
                     )""",
                (cutoff,),
            ).fetchall()
            for row in rows:
                conn.execute(
                    "DELETE FROM oauth_clients WHERE client_id=? AND revoked_at IS NULL",
                    (row["client_id"],),
                )
            conn.commit()
            return len(rows)

    def get_client(self, client_id: str) -> Optional[OAuthClient]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM oauth_clients WHERE client_id=?", (client_id or "",)
            ).fetchone()
        return self._client(row) if row else None

    def list_clients(self) -> List[OAuthClient]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM oauth_clients ORDER BY created_at DESC").fetchall()
        return [self._client(row) for row in rows]

    def revoke_client(self, client_id: str) -> bool:
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE oauth_clients SET revoked_at=? WHERE client_id=? AND revoked_at IS NULL",
                (_now(), client_id),
            )
            conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _client(row: sqlite3.Row) -> OAuthClient:
        return OAuthClient(
            client_id=row["client_id"],
            name=row["name"],
            redirect_uris=_json_list(row["redirect_uris"]),
            scopes=_json_list(row["scopes"]),
            created_at=row["created_at"],
            revoked_at=row["revoked_at"],
        )

    # ── consent ────────────────────────────────────────────────────────
    def has_consent(self, subject: str, client_id: str, scopes: Sequence[str]) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT scopes FROM oauth_consents WHERE subject=? AND client_id=?",
                (subject, client_id),
            ).fetchone()
        return bool(row) and set(scopes).issubset(set(_json_list(row["scopes"])))

    def save_consent(self, subject: str, client_id: str, scopes: Sequence[str]) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """INSERT INTO oauth_consents(subject, client_id, scopes, updated_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(subject, client_id) DO UPDATE SET
                     scopes=excluded.scopes, updated_at=excluded.updated_at""",
                (subject, client_id, json.dumps(list(scopes)), _now()),
            )
            conn.commit()

    # ── codes ──────────────────────────────────────────────────────────
    def save_code(
        self,
        code: str,
        client_id: str,
        subject: str,
        scopes: Sequence[str],
        resource: str,
        redirect_uri: str,
        challenge: str,
        ttl: int = DEFAULT_CODE_TTL,
        *,
        source_token_id: Optional[str] = None,
        memory_access: str = "all",
        allowed_projects: Optional[Sequence[str]] = None,
        allowed_tags: Optional[Sequence[str]] = None,
        allowed_memory_scopes: Optional[Sequence[str]] = None,
    ) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """INSERT INTO oauth_codes
                   (code_hash, client_id, subject, scopes, resource, redirect_uri,
                    challenge, expires_at, used_at, source_token_id, memory_access,
                    allowed_projects, allowed_tags, allowed_memory_scopes)
                   VALUES (?,?,?,?,?,?,?,?,NULL,?,?,?,?,?)""",
                (
                    _hash(code),
                    client_id,
                    subject,
                    json.dumps(list(scopes)),
                    resource,
                    redirect_uri,
                    challenge,
                    _now() + max(1, int(ttl)),
                    source_token_id,
                    memory_access,
                    json.dumps(list(allowed_projects or [])),
                    json.dumps(list(allowed_tags or [])),
                    json.dumps(list(allowed_memory_scopes or [])),
                ),
            )
            conn.commit()

    def consume_code(
        self,
        code: str,
        client_id: str,
        redirect_uri: str,
        verifier: str,
        resource: str,
    ) -> Optional[OAuthCode]:
        """Redeem a code once. Any failed attempt burns it (RFC 6749 §4.1.2)."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM oauth_codes WHERE code_hash=?", (_hash(code),)
            ).fetchone()
            if not row:
                conn.rollback()
                return None
            valid = (
                row["used_at"] is None
                and row["expires_at"] > _now()
                and hmac.compare_digest(str(row["client_id"]), client_id or "")
                and hmac.compare_digest(str(row["redirect_uri"]), redirect_uri or "")
                and hmac.compare_digest(str(row["resource"]), resource or "")
                and hmac.compare_digest(str(row["challenge"]), pkce_challenge(verifier or ""))
            )
            conn.execute("UPDATE oauth_codes SET used_at=? WHERE code_hash=?", (_now(), _hash(code)))
            conn.commit()
        if not valid:
            return None
        return OAuthCode(
            client_id=row["client_id"],
            subject=row["subject"],
            scopes=_json_list(row["scopes"]),
            resource=row["resource"],
            redirect_uri=row["redirect_uri"],
            challenge=row["challenge"],
            expires_at=row["expires_at"],
            source_token_id=row["source_token_id"],
            memory_access=row["memory_access"] or "all",
            allowed_projects=_json_list(row["allowed_projects"]),
            allowed_tags=_json_list(row["allowed_tags"]),
            allowed_memory_scopes=_json_list(row["allowed_memory_scopes"]),
        )

    # ── tokens ─────────────────────────────────────────────────────────
    def issue_tokens(
        self,
        subject: str,
        client_id: str,
        scopes: Sequence[str],
        resource: str,
        family_id: Optional[str] = None,
        access_ttl: int = DEFAULT_ACCESS_TTL,
        refresh_ttl: int = DEFAULT_REFRESH_TTL,
        *,
        source_token_id: Optional[str] = None,
        memory_access: str = "all",
        allowed_projects: Optional[Sequence[str]] = None,
        allowed_tags: Optional[Sequence[str]] = None,
        allowed_memory_scopes: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        family = family_id or secrets.token_hex(16)
        access = _random(ACCESS_PREFIX)
        refresh = _random(REFRESH_PREFIX)
        now = _now()
        with closing(self._connect()) as conn:
            conn.executemany(
                """INSERT INTO oauth_tokens
                   (token_hash, family_id, kind, subject, client_id, scopes,
                    resource, expires_at, revoked_at, created_at, last_used_at,
                    source_token_id, memory_access, allowed_projects,
                    allowed_tags, allowed_memory_scopes)
                   VALUES (?,?,?,?,?,?,?,?,NULL,?,NULL,?,?,?,?,?)""",
                [
                    (
                        _hash(token),
                        family,
                        kind,
                        subject,
                        client_id,
                        json.dumps(list(scopes)),
                        resource,
                        now + ttl,
                        now,
                        source_token_id,
                        memory_access,
                        json.dumps(list(allowed_projects or [])),
                        json.dumps(list(allowed_tags or [])),
                        json.dumps(list(allowed_memory_scopes or [])),
                    )
                    for token, kind, ttl in (
                        (access, "access", access_ttl),
                        (refresh, "refresh", refresh_ttl),
                    )
                ],
            )
            conn.commit()
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": max(1, int(access_ttl)),
            "scope": " ".join(scopes),
        }

    def _token(self, token: str, kind: str) -> Optional[OAuthToken]:
        if not token.startswith(ACCESS_PREFIX if kind == "access" else REFRESH_PREFIX):
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind=?",
                (_hash(token), kind),
            ).fetchone()
        if not row:
            return None
        return OAuthToken(
            token_hash=row["token_hash"],
            kind=row["kind"],
            subject=row["subject"],
            client_id=row["client_id"],
            scopes=_json_list(row["scopes"]),
            resource=row["resource"],
            expires_at=row["expires_at"],
            revoked_at=row["revoked_at"],
            family_id=row["family_id"],
            source_token_id=row["source_token_id"],
            memory_access=row["memory_access"] or "all",
            allowed_projects=_json_list(row["allowed_projects"]),
            allowed_tags=_json_list(row["allowed_tags"]),
            allowed_memory_scopes=_json_list(row["allowed_memory_scopes"]),
        )

    @staticmethod
    def _usable(token: Optional[OAuthToken], resource: str) -> bool:
        return bool(
            token
            and token.revoked_at is None
            and token.expires_at > _now()
            and hmac.compare_digest(token.resource, resource)
        )

    def verify_access(self, token: str, resource: Optional[str] = None) -> Optional[OAuthToken]:
        rec = self._token(token, "access")
        expected = resource or (rec.resource if rec else "")
        if not self._usable(rec, expected):
            return None
        assert rec is not None  # _usable() is True only for a resolved token
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE oauth_tokens SET last_used_at=? WHERE token_hash=?", (_now(), rec.token_hash)
            )
            conn.commit()
        return rec

    def rotate_refresh(
        self,
        token: str,
        resource: str,
        client_id: str,
        access_ttl: int = DEFAULT_ACCESS_TTL,
        refresh_ttl: int = DEFAULT_REFRESH_TTL,
    ) -> Optional[Dict[str, Any]]:
        """Burn a refresh token once and mint a new family for its client."""
        if not token.startswith(REFRESH_PREFIX):
            return None
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='refresh'",
                (_hash(token),),
            ).fetchone()
            if not row:
                conn.rollback()
                return None
            if row["revoked_at"] is not None:
                # Reuse of an already-revoked token: assume theft and kill the
                # whole token family (RFC 6749 refresh-token rotation best
                # practice), including any sibling minted by earlier rotations.
                conn.execute(
                    "UPDATE oauth_tokens SET revoked_at=? WHERE family_id=? AND revoked_at IS NULL",
                    (_now(), row["family_id"]),
                )
                conn.commit()
                return None
            rec = OAuthToken(
                token_hash=row["token_hash"],
                kind=row["kind"],
                subject=row["subject"],
                client_id=row["client_id"],
                scopes=_json_list(row["scopes"]),
                resource=row["resource"],
                expires_at=row["expires_at"],
                revoked_at=row["revoked_at"],
                family_id=row["family_id"],
                source_token_id=row["source_token_id"],
                memory_access=row["memory_access"] or "all",
                allowed_projects=_json_list(row["allowed_projects"]),
                allowed_tags=_json_list(row["allowed_tags"]),
                allowed_memory_scopes=_json_list(row["allowed_memory_scopes"]),
            )
            valid = self._usable(rec, resource) and hmac.compare_digest(
                str(row["client_id"]), client_id or ""
            )
            cur = conn.execute(
                "UPDATE oauth_tokens SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (_now(), row["token_hash"]),
            )
            conn.commit()
            if not valid or cur.rowcount != 1:
                return None
        return self.issue_tokens(
            rec.subject,
            rec.client_id,
            rec.scopes,
            rec.resource,
            family_id=rec.family_id,
            access_ttl=access_ttl,
            refresh_ttl=refresh_ttl,
            source_token_id=rec.source_token_id,
            memory_access=rec.memory_access,
            allowed_projects=rec.allowed_projects,
            allowed_tags=rec.allowed_tags,
            allowed_memory_scopes=rec.allowed_memory_scopes,
        )

    def revoke(self, token: str) -> bool:
        if not token.startswith((ACCESS_PREFIX, REFRESH_PREFIX)):
            return False
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE oauth_tokens SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (_now(), _hash(token)),
            )
            conn.commit()
            return cur.rowcount > 0

    def revoke_user(self, subject: str) -> int:
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE oauth_tokens SET revoked_at=? WHERE subject=? AND revoked_at IS NULL",
                (_now(), subject),
            )
            conn.commit()
            return cur.rowcount
