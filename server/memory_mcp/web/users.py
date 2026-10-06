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

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "username": self.username,
            "role": self.role,
            "created_at": self.created_at,
            "disabled": bool(self.disabled),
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
        return conn

    def _row(self, row: sqlite3.Row) -> User:
        return User(
            username=row["username"],
            role=row["role"],
            created_at=row["created_at"],
            disabled=row["disabled"],
        )

    def create(self, *, username: str, password: str, role: str = "viewer") -> User:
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
                    "INSERT INTO users (username, password_hash, role, created_at, disabled) "
                    "VALUES (?, ?, ?, ?, 0)",
                    (u, hash_password(password), role, created),
                )
            except sqlite3.IntegrityError:
                raise ValueError(f"user already exists: {u}")
        try:
            self._path.chmod(0o600)
        except OSError:
            pass
        return User(username=u, role=role, created_at=created, disabled=0)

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
    ) -> Optional[User]:
        rec = self.get(username)
        if not rec:
            return None
        role_v = normalize_role(role) if role is not None else rec.role
        disabled_v = (1 if disabled else 0) if disabled is not None else rec.disabled
        with closing(self._connect()) as conn, conn:
            if password:
                conn.execute(
                    "UPDATE users SET password_hash = ?, role = ?, disabled = ? WHERE username = ?",
                    (hash_password(password), role_v, disabled_v, username),
                )
            else:
                conn.execute(
                    "UPDATE users SET role = ?, disabled = ? WHERE username = ?",
                    (role_v, disabled_v, username),
                )
        return self.get(username)

    def delete(self, username: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM users WHERE username = ?", (username,))
            return cur.rowcount > 0
