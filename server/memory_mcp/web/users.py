"""Multi-user accounts with roles (SQLite at ``~/.config/memory/users.db``).

Roles:

- ``admin``  — everything, including the admin-only routes (config/tokens/audit).
- ``editor`` — read + write + delete memories (no admin routes).
- ``viewer`` — read only.

The environment admin (``MEMORY_ADMIN_USERNAME`` / ``MEMORY_ADMIN_PASSWORD``) is
the bootstrap root account and is *not* stored here; it always maps to ``admin``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import config_dir

USERS_DB_NAME = "users.db"
ROLES = ("admin", "editor", "viewer")
ROLE_SCOPES: Dict[str, List[str]] = {
    "admin": ["memory:read", "memory:write", "memory:delete", "admin"],
    "editor": ["memory:read", "memory:write", "memory:delete"],
    "viewer": ["memory:read"],
}
_PBKDF2_ITERS = 200_000


def users_path() -> Path:
    return config_dir() / USERS_DB_NAME


def normalize_role(role: str) -> str:
    r = (role or "").strip().lower()
    if r not in ROLES:
        raise ValueError(f"role must be one of: {', '.join(ROLES)}")
    return r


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
    last_login_at: Optional[int] = None

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "username": self.username,
            "role": self.role,
            "created_at": self.created_at,
            "disabled": bool(self.disabled),
            "full_name": self.full_name,
            "email": self.email,
            "note": self.note,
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


class UserStore:
    """SQLite-backed user accounts."""

    def __init__(self, path: Optional[Path] = None):
        self._path = path or users_path()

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
            CREATE TABLE IF NOT EXISTS users (
              username TEXT PRIMARY KEY,
              password_hash TEXT NOT NULL,
              role TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              disabled INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        for col, decl in (
            ("full_name", "TEXT NOT NULL DEFAULT ''"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("last_login_at", "INTEGER"),
        ):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if col not in cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signup_requests (
              id TEXT PRIMARY KEY,
              username TEXT NOT NULL,
              full_name TEXT NOT NULL DEFAULT '',
              email TEXT NOT NULL DEFAULT '',
              note TEXT NOT NULL DEFAULT '',
              password_hash TEXT NOT NULL,
              requested_at INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending'
            )
            """
        )
        return conn

    def _row(self, row: sqlite3.Row) -> User:
        keys = set(row.keys())
        return User(
            username=row["username"],
            role=row["role"],
            created_at=row["created_at"],
            disabled=row["disabled"],
            full_name=row["full_name"] if "full_name" in keys else "",
            email=row["email"] if "email" in keys else "",
            note=row["note"] if "note" in keys else "",
            last_login_at=row["last_login_at"] if "last_login_at" in keys and row["last_login_at"] is not None else None,
        )

    def create_with_hash(self, *, username: str, password_hash: str, role: str = "viewer",
                         full_name: str = "", email: str = "", note: str = "") -> User:
        """Insert a user whose password is already hashed (signup approval)."""
        u = (username or "").strip()
        if not u:
            raise ValueError("username is required")
        role = normalize_role(role)
        import time

        created = int(time.time())
        with closing(self._connect()) as conn, conn:
            try:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, created_at, disabled, "
                    "full_name, email, note) VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                    (u, password_hash, role, created, full_name, email, note),
                )
            except sqlite3.IntegrityError:
                raise ValueError(f"user already exists: {u}")
        try:
            self._path.chmod(0o600)
        except OSError:
            pass
        return User(username=u, role=role, created_at=created, disabled=0,
                    full_name=full_name, email=email, note=note)

    def create(self, *, username: str, password: str, role: str = "viewer",
               full_name: str = "", email: str = "", note: str = "") -> User:
        u = (username or "").strip()
        if not u:
            raise ValueError("username is required")
        if not (password or ""):
            raise ValueError("password is required")
        role = normalize_role(role)
        import time

        created = int(time.time())
        with closing(self._connect()) as conn, conn:
            try:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, created_at, disabled, "
                    "full_name, email, note) VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                    (u, hash_password(password), role, created, full_name, email, note),
                )
            except sqlite3.IntegrityError:
                raise ValueError(f"user already exists: {u}")
        try:
            self._path.chmod(0o600)
        except OSError:
            pass
        return User(username=u, role=role, created_at=created, disabled=0,
                    full_name=full_name, email=email, note=note)

    def list(self) -> List[User]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
        return [self._row(r) for r in rows]

    def get(self, username: str) -> Optional[User]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
        return self._row(row) if row else None

    def verify(self, username: str, password: str) -> Optional[User]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
        if not row or row["disabled"]:
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        return self._row(row)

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
    ) -> Optional[User]:
        rec = self.get(username)
        if not rec:
            return None
        role_v = normalize_role(role) if role is not None else rec.role
        disabled_v = (1 if disabled else 0) if disabled is not None else rec.disabled
        name_v = full_name if full_name is not None else rec.full_name
        email_v = email if email is not None else rec.email
        note_v = note if note is not None else rec.note
        with closing(self._connect()) as conn, conn:
            if password:
                conn.execute(
                    "UPDATE users SET password_hash = ?, role = ?, disabled = ?, "
                    "full_name = ?, email = ?, note = ? WHERE username = ?",
                    (hash_password(password), role_v, disabled_v, name_v, email_v, note_v, username),
                )
            else:
                conn.execute(
                    "UPDATE users SET role = ?, disabled = ?, full_name = ?, email = ?, note = ? "
                    "WHERE username = ?",
                    (role_v, disabled_v, name_v, email_v, note_v, username),
                )
        return self.get(username)

    def touch_login(self, username: str) -> None:
        import time

        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE username = ?",
                (int(time.time()), username),
            )

    def delete(self, username: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM users WHERE username = ?", (username,))
            return cur.rowcount > 0


class SignupStore:
    """Access requests awaiting admin approval (same users.db)."""

    def __init__(self, path: Optional[Path] = None):
        self._users = UserStore(path)
        self._path = self._users.path

    def request(self, *, username: str, password: str, full_name: str = "",
                email: str = "", note: str = "") -> SignupRequest:
        u = (username or "").strip()
        if not u:
            raise ValueError("username is required")
        if not (password or ""):
            raise ValueError("password is required")
        if self._users.get(u):
            raise ValueError(f"user already exists: {u}")
        import time
        import uuid

        rid = "req_" + uuid.uuid4().hex[:12]
        now = int(time.time())
        with closing(self._users._connect()) as conn, conn:
            dup = conn.execute(
                "SELECT id FROM signup_requests WHERE username = ? AND status = 'pending'",
                (u,),
            ).fetchone()
            if dup:
                raise ValueError(f"a request for {u} is already pending")
            conn.execute(
                "INSERT INTO signup_requests (id, username, full_name, email, note, "
                "password_hash, requested_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
                (rid, u, full_name.strip(), email.strip(), note.strip(),
                 hash_password(password), now),
            )
        return SignupRequest(id=rid, username=u, full_name=full_name.strip(),
                             email=email.strip(), note=note.strip(),
                             requested_at=now, status="pending")

    def list_pending(self) -> List[SignupRequest]:
        with closing(self._users._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM signup_requests WHERE status = 'pending' ORDER BY requested_at"
            ).fetchall()
        return [
            SignupRequest(
                id=r["id"], username=r["username"], full_name=r["full_name"],
                email=r["email"], note=r["note"], requested_at=r["requested_at"],
                status=r["status"],
            )
            for r in rows
        ]

    def get(self, rid: str) -> Optional[SignupRequest]:
        with closing(self._users._connect()) as conn:
            r = conn.execute(
                "SELECT * FROM signup_requests WHERE id = ?", (rid,)
            ).fetchone()
        if not r:
            return None
        return SignupRequest(
            id=r["id"], username=r["username"], full_name=r["full_name"],
            email=r["email"], note=r["note"], requested_at=r["requested_at"],
            status=r["status"],
        )

    def approve(self, rid: str, role: str = "viewer") -> Optional[User]:
        rec = self.get(rid)
        if not rec or rec.status != "pending":
            return None
        with closing(self._users._connect()) as conn, conn:
            row = conn.execute(
                "SELECT password_hash FROM signup_requests WHERE id = ?", (rid,)
            ).fetchone()
            user = self._users.create_with_hash(
                username=rec.username, password_hash=row["password_hash"], role=role,
                full_name=rec.full_name, email=rec.email, note=rec.note,
            )
            conn.execute(
                "UPDATE signup_requests SET status = 'approved' WHERE id = ?", (rid,)
            )
        return user

    def deny(self, rid: str) -> bool:
        rec = self.get(rid)
        if not rec or rec.status != "pending":
            return False
        with closing(self._users._connect()) as conn, conn:
            conn.execute(
                "UPDATE signup_requests SET status = 'denied' WHERE id = ?", (rid,)
            )
        return True
