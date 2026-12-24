"""Multi-user accounts with roles (MongoDB ``users`` + ``signup_requests``).

Roles:

- ``admin``  — everything, including the admin-only routes (config/tokens/audit).
- ``editor`` — read + write + delete memories (no admin routes).
- ``viewer`` — read only.

The environment admin (``MEMORY_ADMIN_USERNAME`` / ``MEMORY_ADMIN_PASSWORD``) is
the bootstrap root account and is *not* stored here; it always maps to ``admin``.

A leftover SQLite ``users.db`` is imported once if the Mongo ``users`` collection
is empty, then renamed to ``users.db.migrated-to-mongo``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from .. import mongo_db
from ..config import config_dir
from ..mongo_db import StoreUnavailable

log = logging.getLogger(__name__)

USERS_DB_NAME = "users.db"
USERS_COLLECTION = "users"
SIGNUP_COLLECTION = "signup_requests"
ROLES = ("admin", "editor", "viewer")
MANAGEMENT_PERMISSIONS = frozenset({"workspace:manage", "tag:manage"})
WORKSPACE_ACCESS_VALUES = frozenset({"all", "selected"})
ROLE_SCOPES: Dict[str, List[str]] = {
    "admin": ["memory:read", "memory:write", "memory:delete", "admin"],
    "editor": ["memory:read", "memory:write", "memory:delete"],
    "viewer": ["memory:read"],
}
_PBKDF2_ITERS = 200_000

UsersUnavailable = StoreUnavailable


def users_path() -> Path:
    return config_dir() / USERS_DB_NAME


def bind_mongo_client(client: Optional[Any], db: str = "test_memory") -> None:
    """Tests: pin every Mongo-backed store to a mongomock client (or clear)."""
    mongo_db.bind_test_client(client, db)


def normalize_role(role: str) -> str:
    r = (role or "").strip().lower()
    if r not in ROLES:
        raise ValueError(f"role must be one of: {', '.join(ROLES)}")
    return r


def normalize_permissions(permissions: Optional[List[str]], *, role: str) -> List[str]:
    """Validate user management grants; memory capabilities remain role-based."""
    normalized_role = normalize_role(role)
    cleaned = sorted({str(value).strip() for value in (permissions or []) if str(value).strip()})
    invalid = [value for value in cleaned if value not in MANAGEMENT_PERMISSIONS]
    if invalid:
        raise ValueError(f"invalid management permission: {', '.join(invalid)}")
    if normalized_role == "admin":
        return sorted(set(cleaned) | MANAGEMENT_PERMISSIONS)
    return cleaned


def normalize_workspace_access(value: Optional[str], *, default: str) -> str:
    access = (value or default).strip().lower()
    if access not in WORKSPACE_ACCESS_VALUES:
        raise ValueError("workspace_access must be 'all' or 'selected'")
    return access


def normalize_allowed_workspaces(values: Optional[List[str]]) -> List[str]:
    """Clean selected workspace slugs; registry existence is validated later."""
    result: List[str] = []
    for value in values or []:
        slug = str(value).strip()
        if not slug:
            continue
        if len(slug) > 80:
            raise ValueError("workspace slug too long")
        if slug not in result:
            result.append(slug)
    return result


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode(), salt, _PBKDF2_ITERS)
    return "pbkdf2${}${}${}".format(
        _PBKDF2_ITERS,
        base64.b64encode(salt).decode(),
        base64.b64encode(dk).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b, dk_b = (stored or "").split("$")
        if algo != "pbkdf2":
            return False
        salt = base64.b64decode(salt_b)
        expected = base64.b64decode(dk_b)
        dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode(), salt, int(iters))
        return hmac.compare_digest(dk, expected)
    except Exception:  # noqa: BLE001
        return False


@dataclass
class User:
    username: str
    role: str
    created_at: int
    disabled: int
    full_name: str = ""
    email: str = ""
    note: str = ""
    permissions: List[str] = field(default_factory=list)
    workspace_access: str = "all"
    allowed_workspaces: List[str] = field(default_factory=list)
    last_login_at: Optional[int] = None
    principal_id: Optional[str] = None

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "username": self.username,
            "principal_id": self.principal_id,
            "role": self.role,
            "created_at": self.created_at,
            "disabled": bool(self.disabled),
            "full_name": self.full_name,
            "email": self.email,
            "note": self.note,
            "permissions": list(self.permissions),
            "workspace_access": self.workspace_access,
            "allowed_workspaces": list(self.allowed_workspaces),
            "last_login_at": self.last_login_at,
        }


@dataclass
class SignupRequest:
    id: str
    username: str
    full_name: str
    email: str
    note: str
    requested_at: int
    status: str

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "full_name": self.full_name,
            "email": self.email,
            "note": self.note,
            "requested_at": self.requested_at,
            "status": self.status,
        }


def _setup(db) -> None:
    db[USERS_COLLECTION].create_index("username", unique=True)
    db[SIGNUP_COLLECTION].create_index("username")
    db[SIGNUP_COLLECTION].create_index([("status", ASCENDING), ("requested_at", ASCENDING)])
    _maybe_migrate_sqlite(db)
    users = db[USERS_COLLECTION]
    users.create_index("principal_id", unique=True, sparse=True)
    # Concurrent workers can backfill legacy accounts, never legacy memories.
    missing = {"principal_id": {"$exists": False}}
    for row in users.find(missing, {"_id": 1}):
        users.update_one({"_id": row["_id"], **missing},
                         {"$set": {"principal_id": "usr_" + uuid.uuid4().hex}})


def _users_coll():
    return mongo_db.ensure_once("users", _setup)[USERS_COLLECTION]


def user_principal(username: str) -> Optional[str]:
    user = UserStore().get(username)
    return user.principal_id if user and not user.disabled else None


def user_by_principal(principal: str) -> Optional[User]:
    if not isinstance(principal, str) or not principal.startswith("usr_"):
        return None
    return _user_from_doc(_users_coll().find_one({"principal_id": principal}))


def _signup_coll():
    return mongo_db.ensure_once("users", _setup)[SIGNUP_COLLECTION]


def _user_from_doc(doc: Optional[Dict[str, Any]]) -> Optional[User]:
    if not doc:
        return None
    username = str(doc.get("username") or doc.get("_id") or "")
    role = normalize_role(str(doc.get("role") or "viewer"))
    access_mode = "all" if role == "admin" else normalize_workspace_access(
        doc.get("workspace_access"), default="all"
    )
    return User(
        username=username,
        principal_id=doc.get("principal_id"),
        role=role,
        created_at=int(doc.get("created_at") or 0),
        disabled=1 if doc.get("disabled") else 0,
        full_name=str(doc.get("full_name") or ""),
        email=str(doc.get("email") or ""),
        note=str(doc.get("note") or ""),
        permissions=normalize_permissions(
            [p for p in doc.get("permissions", []) if p in MANAGEMENT_PERMISSIONS],
            role=role,
        ),
        workspace_access=access_mode,
        allowed_workspaces=(
            [] if access_mode == "all"
            else normalize_allowed_workspaces(doc.get("allowed_workspaces", []))
        ),
        last_login_at=int(doc["last_login_at"]) if doc.get("last_login_at") is not None else None,
    )


def _signup_from_doc(doc: Optional[Dict[str, Any]]) -> Optional[SignupRequest]:
    if not doc:
        return None
    return SignupRequest(
        id=str(doc.get("_id") or doc.get("id") or ""),
        username=str(doc.get("username") or ""),
        full_name=str(doc.get("full_name") or ""),
        email=str(doc.get("email") or ""),
        note=str(doc.get("note") or ""),
        requested_at=int(doc.get("requested_at") or 0),
        status=str(doc.get("status") or "pending"),
    )


def _maybe_migrate_sqlite(db) -> None:
    path = users_path()
    if not path.is_file():
        return
    try:
        if db[USERS_COLLECTION].count_documents({}) > 0:
            return
    except Exception:  # noqa: BLE001
        return
    try:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return
    n_users = 0
    n_reqs = 0
    with closing(conn):
        try:
            rows = conn.execute("SELECT * FROM users").fetchall()
        except sqlite3.Error:
            rows = []
        for row in rows:
            keys = set(row.keys())
            username = row["username"]
            doc = {
                "_id": username,
                "username": username,
                "password_hash": row["password_hash"],
                "role": row["role"],
                "created_at": int(row["created_at"]),
                "disabled": int(row["disabled"] or 0),
                "full_name": row["full_name"] if "full_name" in keys else "",
                "email": row["email"] if "email" in keys else "",
                "note": row["note"] if "note" in keys else "",
                "last_login_at": row["last_login_at"] if "last_login_at" in keys else None,
            }
            try:
                db[USERS_COLLECTION].insert_one(doc)
                n_users += 1
            except DuplicateKeyError:
                continue
        try:
            reqs = conn.execute("SELECT * FROM signup_requests").fetchall()
        except sqlite3.Error:
            reqs = []
        for row in reqs:
            rid = row["id"]
            doc = {
                "_id": rid,
                "username": row["username"],
                "full_name": row["full_name"] if "full_name" in row.keys() else "",
                "email": row["email"] if "email" in row.keys() else "",
                "note": row["note"] if "note" in row.keys() else "",
                "password_hash": row["password_hash"],
                "requested_at": int(row["requested_at"]),
                "status": row["status"] if "status" in row.keys() else "pending",
            }
            try:
                db[SIGNUP_COLLECTION].insert_one(doc)
                n_reqs += 1
            except DuplicateKeyError:
                continue
    dest = path.with_name(path.name + ".migrated-to-mongo")
    try:
        path.replace(dest)
    except OSError:
        log.warning("users: migrated SQLite but could not rename %s", path)
        return
    log.info("users: migrated %s accounts and %s signup requests from %s", n_users, n_reqs, path)


class UserStore:
    """Mongo-backed user accounts (same database as memories)."""

    def __init__(self, path: Optional[Path] = None, *, mongo_client: Optional[Any] = None):
        # ``path`` is ignored (kept so older tests/callers still construct).
        if mongo_client is not None:
            bind_mongo_client(mongo_client)

    def create_with_hash(
        self,
        *,
        username: str,
        password_hash: str,
        role: str = "viewer",
        full_name: str = "",
        email: str = "",
        note: str = "",
        permissions: Optional[List[str]] = None,
        workspace_access: Optional[str] = None,
        allowed_workspaces: Optional[List[str]] = None,
    ) -> User:
        """Insert a user whose password is already hashed (signup approval)."""
        u = (username or "").strip()
        if not u:
            raise ValueError("username is required")
        role = normalize_role(role)
        permissions = normalize_permissions(permissions, role=role)
        access_mode = "all" if role == "admin" else normalize_workspace_access(
            workspace_access, default="selected"
        )
        workspaces = (
            [] if access_mode == "all" else normalize_allowed_workspaces(allowed_workspaces)
        )
        created = int(time.time())
        doc = {
            "_id": u,
            "principal_id": "usr_" + uuid.uuid4().hex,
            "username": u,
            "password_hash": password_hash,
            "role": role,
            "created_at": created,
            "disabled": 0,
            "full_name": full_name,
            "email": email,
            "note": note,
            "permissions": permissions,
            "workspace_access": access_mode,
            "allowed_workspaces": workspaces,
            "last_login_at": None,
        }
        try:
            _users_coll().insert_one(doc)
        except DuplicateKeyError as exc:
            raise ValueError(f"user already exists: {u}") from exc
        return User(
            username=u,
            principal_id=doc["principal_id"],
            role=role,
            created_at=created,
            disabled=0,
            full_name=full_name,
            email=email,
            note=note,
            permissions=permissions,
            workspace_access=access_mode,
            allowed_workspaces=workspaces,
        )

    def create(
        self,
        *,
        username: str,
        password: str,
        role: str = "viewer",
        full_name: str = "",
        email: str = "",
        note: str = "",
        permissions: Optional[List[str]] = None,
        workspace_access: Optional[str] = None,
        allowed_workspaces: Optional[List[str]] = None,
    ) -> User:
        u = (username or "").strip()
        if not u:
            raise ValueError("username is required")
        if not (password or ""):
            raise ValueError("password is required")
        return self.create_with_hash(
            username=u,
            password_hash=hash_password(password),
            role=role,
            full_name=full_name,
            email=email,
            note=note,
            permissions=permissions,
            workspace_access=workspace_access,
            allowed_workspaces=allowed_workspaces,
        )

    def list(self) -> List[User]:
        rows = _users_coll().find({}, {"password_hash": 0}).sort("username", ASCENDING)
        return [u for u in (_user_from_doc(r) for r in rows) if u]

    def get(self, username: str) -> Optional[User]:
        if not username:
            return None
        return _user_from_doc(_users_coll().find_one({"_id": username}))

    def verify(self, username: str, password: str) -> Optional[User]:
        if not username:
            return None
        row = _users_coll().find_one({"_id": username})
        if not row or row.get("disabled"):
            return None
        if not verify_password(password, row.get("password_hash") or ""):
            return None
        return _user_from_doc(row)

    def update(
        self,
        username: str,
        *,
        role: Optional[str] = None,
        password: Optional[str] = None,
        disabled: Optional[bool] = None,
        full_name: Optional[str] = None,
        email: Optional[str] = None,
        note: Optional[str] = None,
        permissions: Optional[List[str]] = None,
        workspace_access: Optional[str] = None,
        allowed_workspaces: Optional[List[str]] = None,
    ) -> Optional[User]:
        rec = self.get(username)
        if not rec:
            return None
        new_role = normalize_role(role) if role is not None else rec.role
        access_mode = (
            "all" if new_role == "admin"
            else normalize_workspace_access(workspace_access, default=rec.workspace_access)
        )
        selected = (
            [] if access_mode == "all"
            else normalize_allowed_workspaces(
                allowed_workspaces if allowed_workspaces is not None else rec.allowed_workspaces
            )
        )
        fields: Dict[str, Any] = {
            "role": new_role,
            "permissions": normalize_permissions(
                permissions if permissions is not None else rec.permissions, role=new_role
            ),
            "workspace_access": access_mode,
            "allowed_workspaces": selected,
            "disabled": (1 if disabled else 0) if disabled is not None else rec.disabled,
            "full_name": full_name if full_name is not None else rec.full_name,
            "email": email if email is not None else rec.email,
            "note": note if note is not None else rec.note,
        }
        if password:
            fields["password_hash"] = hash_password(password)
        _users_coll().update_one({"_id": username}, {"$set": fields})
        return self.get(username)

    def touch_login(self, username: str) -> None:
        _users_coll().update_one(
            {"_id": username},
            {"$set": {"last_login_at": int(time.time())}},
        )

    def delete(self, username: str) -> bool:
        res = _users_coll().delete_one({"_id": username})
        return bool(res.deleted_count)


class SignupStore:
    """Access requests awaiting admin approval (Mongo ``signup_requests``)."""

    def __init__(self, path: Optional[Path] = None):
        self._users = UserStore(path)

    def request(
        self,
        *,
        username: str,
        password: str,
        full_name: str = "",
        email: str = "",
        note: str = "",
    ) -> SignupRequest:
        u = (username or "").strip()
        if not u:
            raise ValueError("username is required")
        if not (password or ""):
            raise ValueError("password is required")
        if self._users.get(u):
            raise ValueError(f"user already exists: {u}")
        if _signup_coll().find_one({"username": u, "status": "pending"}):
            raise ValueError(f"a request for {u} is already pending")
        rid = "req_" + uuid.uuid4().hex[:12]
        now = int(time.time())
        _signup_coll().insert_one(
            {
                "_id": rid,
                "username": u,
                "full_name": full_name.strip(),
                "email": email.strip(),
                "note": note.strip(),
                "password_hash": hash_password(password),
                "requested_at": now,
                "status": "pending",
            }
        )
        return SignupRequest(
            id=rid,
            username=u,
            full_name=full_name.strip(),
            email=email.strip(),
            note=note.strip(),
            requested_at=now,
            status="pending",
        )

    def list_pending(self) -> List[SignupRequest]:
        rows = _signup_coll().find({"status": "pending"}).sort("requested_at", ASCENDING)
        return [r for r in (_signup_from_doc(doc) for doc in rows) if r]

    def get(self, rid: str) -> Optional[SignupRequest]:
        return _signup_from_doc(_signup_coll().find_one({"_id": rid}))

    def approve(
        self,
        rid: str,
        role: str = "viewer",
        *,
        permissions: Optional[List[str]] = None,
        workspace_access: Optional[str] = None,
        allowed_workspaces: Optional[List[str]] = None,
    ) -> Optional[User]:
        doc = _signup_coll().find_one({"_id": rid, "status": "pending"})
        if not doc:
            return None
        rec = _signup_from_doc(doc)
        if not rec:
            return None
        user = self._users.create_with_hash(
            username=rec.username,
            password_hash=doc["password_hash"],
            role=role,
            full_name=rec.full_name,
            email=rec.email,
            note=rec.note,
            permissions=permissions,
            workspace_access=workspace_access,
            allowed_workspaces=allowed_workspaces,
        )
        _signup_coll().update_one({"_id": rid}, {"$set": {"status": "approved"}})
        return user

    def deny(self, rid: str) -> bool:
        rec = self.get(rid)
        if not rec or rec.status != "pending":
            return False
        _signup_coll().update_one({"_id": rid}, {"$set": {"status": "denied"}})
        return True
