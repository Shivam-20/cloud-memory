"""Mongo store for the built-in OAuth 2.1 authorization server.

Only SHA-256 hashes of codes and tokens are persisted. Collections:
``oauth_clients``, ``oauth_codes``, ``oauth_tokens``, ``oauth_consents`` (same
database as memories). Codes and tokens carry an ``expires_dt`` date with a
TTL index, so expired rows are cleaned up by Mongo. A leftover SQLite
``oauth.db`` is imported once, then renamed ``oauth.db.migrated-to-mongo``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import PyMongoError

from .. import mongo_db, sqlite_migration
from ..mongo_db import StoreUnavailable
from ..sqlite_migration import CODE_TTL_GRACE_SEC, TOKEN_TTL_GRACE_SEC, consent_id, ttl_date

log = logging.getLogger(__name__)

OAUTH_DB_NAME = sqlite_migration.OAUTH_DB_NAME
CLIENTS_COLLECTION = "oauth_clients"
CODES_COLLECTION = "oauth_codes"
TOKENS_COLLECTION = "oauth_tokens"
CONSENTS_COLLECTION = "oauth_consents"
ACCESS_PREFIX = "moa_"
REFRESH_PREFIX = "mor_"
CODE_PREFIX = "moc_"

DEFAULT_ACCESS_TTL = 3600
DEFAULT_REFRESH_TTL = 60 * 60 * 24 * 30
DEFAULT_CODE_TTL = 60
STALE_CLIENT_MAX_AGE_SEC = 60 * 60 * 24 * 30


def oauth_path() -> Path:
    return sqlite_migration.oauth_db_path()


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


def _str_list(value: Any) -> List[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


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
    workspace_access: str = "all"
    allowed_workspaces: List[str] = field(default_factory=list)
    allowed_tag_slugs: List[str] = field(default_factory=list)
    scope_acl: bool = False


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
    workspace_access: str = "all"
    allowed_workspaces: List[str] = field(default_factory=list)
    allowed_tag_slugs: List[str] = field(default_factory=list)
    scope_acl: bool = False


def _setup(db: Any) -> None:
    db[CLIENTS_COLLECTION].create_index([("created_at", DESCENDING)])
    db[CODES_COLLECTION].create_index("expires_dt", expireAfterSeconds=0)
    tokens = db[TOKENS_COLLECTION]
    tokens.create_index("family_id")
    tokens.create_index("subject")
    tokens.create_index("client_id")
    tokens.create_index("expires_dt", expireAfterSeconds=0)
    db[CONSENTS_COLLECTION].create_index("client_id")
    sqlite_migration.migrate_oauth_db(db)


def _grants(
    source_token_id: Optional[str],
    memory_access: str,
    allowed_projects: Optional[Sequence[str]],
    allowed_tags: Optional[Sequence[str]],
    allowed_memory_scopes: Optional[Sequence[str]],
    workspace_access: str = "all",
    allowed_workspaces: Optional[Sequence[str]] = None,
    allowed_tag_slugs: Optional[Sequence[str]] = None,
    scope_acl: bool = False,
) -> Dict[str, Any]:
    workspaces = list(allowed_workspaces if allowed_workspaces is not None else (allowed_projects or []))
    return {
        "source_token_id": source_token_id,
        "memory_access": memory_access,
        "allowed_projects": workspaces,
        "allowed_tags": list(allowed_tags or []),
        "allowed_tag_slugs": list(allowed_tag_slugs or []),
        "allowed_memory_scopes": list(allowed_memory_scopes or []),
        "workspace_access": workspace_access,
        "allowed_workspaces": workspaces if workspace_access != "all" else [],
        "scope_acl": bool(scope_acl),
    }


class OAuthTokenStore:
    """Mongo-backed clients, one-time codes and hashed access/refresh tokens."""

    def __init__(self, path: Optional[Path] = None):
        # ``path`` is ignored (kept so older tests/callers still construct).
        self._path = path or oauth_path()

    @property
    def path(self) -> Path:
        return self._path

    @staticmethod
    def _db() -> Any:
        return mongo_db.ensure_once("oauth", _setup)

    def _clients(self) -> Any:
        return self._db()[CLIENTS_COLLECTION]

    def _codes(self) -> Any:
        return self._db()[CODES_COLLECTION]

    def _tokens(self) -> Any:
        return self._db()[TOKENS_COLLECTION]

    def _consents(self) -> Any:
        return self._db()[CONSENTS_COLLECTION]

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
        self._clients().insert_one(
            {
                "_id": client.client_id,
                "name": client.name,
                "redirect_uris": client.redirect_uris,
                "scopes": client.scopes,
                "created_at": client.created_at,
                "revoked_at": None,
            }
        )
        return client

    def sweep_stale_clients(self, max_age_sec: int = STALE_CLIENT_MAX_AGE_SEC) -> int:
        """Delete clients older than max_age_sec that never issued a token or
        earned consent — dead registration spam, not real users."""
        cutoff = int(time.time()) - max_age_sec
        candidates = self._clients().find(
            {"revoked_at": None, "created_at": {"$lt": cutoff}}, {"_id": 1}
        )
        removed = 0
        for doc in candidates:
            cid = doc["_id"]
            if self._tokens().find_one({"client_id": cid}, {"_id": 1}):
                continue
            if self._consents().find_one({"client_id": cid}, {"_id": 1}):
                continue
            removed += self._clients().delete_one({"_id": cid, "revoked_at": None}).deleted_count
        return removed

    def get_client(self, client_id: str) -> Optional[OAuthClient]:
        doc = self._clients().find_one({"_id": client_id or ""})
        return self._client(doc) if doc else None

    def list_clients(self) -> List[OAuthClient]:
        rows = self._clients().find({}).sort([("created_at", DESCENDING), ("_id", DESCENDING)])
        return [self._client(doc) for doc in rows]

    def revoke_client(self, client_id: str) -> bool:
        res = self._clients().update_one(
            {"_id": client_id, "revoked_at": None}, {"$set": {"revoked_at": _now()}}
        )
        return res.modified_count > 0

    @staticmethod
    def _client(doc: Dict[str, Any]) -> OAuthClient:
        return OAuthClient(
            client_id=doc["_id"],
            name=doc.get("name") or "",
            redirect_uris=_str_list(doc.get("redirect_uris")),
            scopes=_str_list(doc.get("scopes")),
            created_at=int(doc.get("created_at") or 0),
            revoked_at=doc.get("revoked_at"),
        )

    # ── consent ────────────────────────────────────────────────────────
    def has_consent(self, subject: str, client_id: str, scopes: Sequence[str]) -> bool:
        doc = self._consents().find_one({"_id": consent_id(subject, client_id)})
        return bool(doc) and set(scopes).issubset(set(_str_list(doc.get("scopes"))))

    def save_consent(self, subject: str, client_id: str, scopes: Sequence[str]) -> None:
        self._consents().update_one(
            {"_id": consent_id(subject, client_id)},
            {
                "$set": {
                    "subject": subject,
                    "client_id": client_id,
                    "scopes": list(scopes),
                    "updated_at": _now(),
                }
            },
            upsert=True,
        )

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
        workspace_access: str = "all",
        allowed_workspaces: Optional[Sequence[str]] = None,
        allowed_tag_slugs: Optional[Sequence[str]] = None,
        scope_acl: bool = False,
    ) -> None:
        expires = _now() + max(1, int(ttl))
        self._codes().insert_one(
            {
                "_id": _hash(code),
                "client_id": client_id,
                "subject": subject,
                "scopes": list(scopes),
                "resource": resource,
                "redirect_uri": redirect_uri,
                "challenge": challenge,
                "expires_at": expires,
                "expires_dt": ttl_date(expires, CODE_TTL_GRACE_SEC),
                "used_at": None,
                **_grants(
                    source_token_id, memory_access, allowed_projects, allowed_tags,
                    allowed_memory_scopes, workspace_access, allowed_workspaces,
                    allowed_tag_slugs, scope_acl,
                ),
            }
        )

    def consume_code(
        self,
        code: str,
        client_id: str,
        redirect_uri: str,
        verifier: str,
        resource: str,
    ) -> Optional[OAuthCode]:
        """Redeem a code once. Any failed attempt burns it (RFC 6749 §4.1.2)."""
        doc = self._codes().find_one_and_update(
            {"_id": _hash(code), "used_at": None},
            {"$set": {"used_at": _now()}},
            return_document=ReturnDocument.BEFORE,
        )
        if not doc:
            return None
        valid = (
            int(doc["expires_at"]) > _now()
            and hmac.compare_digest(str(doc["client_id"]), client_id or "")
            and hmac.compare_digest(str(doc["redirect_uri"]), redirect_uri or "")
            and hmac.compare_digest(str(doc["resource"]), resource or "")
            and hmac.compare_digest(str(doc["challenge"]), pkce_challenge(verifier or ""))
        )
        if not valid:
            return None
        return OAuthCode(
            client_id=doc["client_id"],
            subject=doc["subject"],
            scopes=_str_list(doc.get("scopes")),
            resource=doc["resource"],
            redirect_uri=doc["redirect_uri"],
            challenge=doc["challenge"],
            expires_at=int(doc["expires_at"]),
            source_token_id=doc.get("source_token_id"),
            memory_access=doc.get("memory_access") or "all",
            allowed_projects=_str_list(doc.get("allowed_projects")),
            allowed_tags=_str_list(doc.get("allowed_tags")),
            allowed_memory_scopes=_str_list(doc.get("allowed_memory_scopes")),
            workspace_access=doc.get("workspace_access") or "all",
            allowed_workspaces=_str_list(doc.get("allowed_workspaces")) or _str_list(doc.get("allowed_projects")),
            allowed_tag_slugs=_str_list(doc.get("allowed_tag_slugs")),
            scope_acl=bool(doc.get("scope_acl", False)),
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
        workspace_access: str = "all",
        allowed_workspaces: Optional[Sequence[str]] = None,
        allowed_tag_slugs: Optional[Sequence[str]] = None,
        scope_acl: bool = False,
    ) -> Dict[str, Any]:
        family = family_id or secrets.token_hex(16)
        access = _random(ACCESS_PREFIX)
        refresh = _random(REFRESH_PREFIX)
        now = _now()
        grants = _grants(
            source_token_id, memory_access, allowed_projects, allowed_tags,
            allowed_memory_scopes, workspace_access, allowed_workspaces,
            allowed_tag_slugs, scope_acl,
        )
        docs = []
        for token, kind, ttl in ((access, "access", access_ttl), (refresh, "refresh", refresh_ttl)):
            expires = now + ttl
            docs.append(
                {
                    "_id": _hash(token),
                    "family_id": family,
                    "kind": kind,
                    "subject": subject,
                    "client_id": client_id,
                    "scopes": list(scopes),
                    "resource": resource,
                    "expires_at": expires,
                    "expires_dt": ttl_date(expires, TOKEN_TTL_GRACE_SEC),
                    "revoked_at": None,
                    "created_at": now,
                    "last_used_at": None,
                    **grants,
                }
            )
        self._tokens().insert_many(docs)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": max(1, int(access_ttl)),
            "scope": " ".join(scopes),
        }

    @staticmethod
    def _to_token(doc: Dict[str, Any]) -> OAuthToken:
        return OAuthToken(
            token_hash=doc["_id"],
            kind=doc["kind"],
            subject=doc["subject"],
            client_id=doc["client_id"],
            scopes=_str_list(doc.get("scopes")),
            resource=doc.get("resource") or "",
            expires_at=int(doc["expires_at"]),
            revoked_at=doc.get("revoked_at"),
            family_id=doc["family_id"],
            source_token_id=doc.get("source_token_id"),
            memory_access=doc.get("memory_access") or "all",
            allowed_projects=_str_list(doc.get("allowed_projects")),
            allowed_tags=_str_list(doc.get("allowed_tags")),
            allowed_memory_scopes=_str_list(doc.get("allowed_memory_scopes")),
            workspace_access=doc.get("workspace_access") or "all",
            allowed_workspaces=_str_list(doc.get("allowed_workspaces")) or _str_list(doc.get("allowed_projects")),
            allowed_tag_slugs=_str_list(doc.get("allowed_tag_slugs")),
            scope_acl=bool(doc.get("scope_acl", False)),
        )

    def _token(self, token: str, kind: str) -> Optional[OAuthToken]:
        if not token.startswith(ACCESS_PREFIX if kind == "access" else REFRESH_PREFIX):
            return None
        doc = self._tokens().find_one({"_id": _hash(token), "kind": kind})
        return self._to_token(doc) if doc else None

    @staticmethod
    def _usable(token: Optional[OAuthToken], resource: str) -> bool:
        return bool(
            token
            and token.revoked_at is None
            and token.expires_at > _now()
            and hmac.compare_digest(token.resource, resource)
        )

    def verify_access(self, token: str, resource: Optional[str] = None) -> Optional[OAuthToken]:
        """Resolve a usable access token. Fails closed when Mongo is unavailable."""
        try:
            rec = self._token(token, "access")
            expected = resource or (rec.resource if rec else "")
            if not self._usable(rec, expected):
                return None
            assert rec is not None  # _usable() is True only for a resolved token
            self._tokens().update_one(
                {"_id": rec.token_hash}, {"$set": {"last_used_at": _now()}}
            )
        except (StoreUnavailable, PyMongoError):
            log.warning("oauth verify: token store unavailable", exc_info=True)
            return None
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
        token_hash = _hash(token)
        doc = self._tokens().find_one_and_update(
            {"_id": token_hash, "kind": "refresh", "revoked_at": None},
            {"$set": {"revoked_at": _now()}},
            return_document=ReturnDocument.BEFORE,
        )
        if not doc:
            burned = self._tokens().find_one({"_id": token_hash, "kind": "refresh"})
            if burned is not None:
                # Reuse of an already-revoked token: assume theft and kill the
                # whole token family (RFC 6749 refresh-token rotation best
                # practice), including any sibling minted by earlier rotations.
                self._tokens().update_many(
                    {"family_id": burned["family_id"], "revoked_at": None},
                    {"$set": {"revoked_at": _now()}},
                )
            return None
        rec = self._to_token(doc)
        valid = self._usable(rec, resource) and hmac.compare_digest(
            str(rec.client_id), client_id or ""
        )
        if not valid:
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
            workspace_access=rec.workspace_access,
            allowed_workspaces=rec.allowed_workspaces,
            allowed_tag_slugs=rec.allowed_tag_slugs,
            scope_acl=rec.scope_acl,
        )

    def revoke(self, token: str) -> bool:
        if not token.startswith((ACCESS_PREFIX, REFRESH_PREFIX)):
            return False
        res = self._tokens().update_one(
            {"_id": _hash(token), "revoked_at": None}, {"$set": {"revoked_at": _now()}}
        )
        return res.modified_count > 0

    def revoke_user(self, subject: str) -> int:
        res = self._tokens().update_many(
            {"subject": subject, "revoked_at": None}, {"$set": {"revoked_at": _now()}}
        )
        return res.modified_count
