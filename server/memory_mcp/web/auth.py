"""Admin session auth + API token scope checks for the hosted web UI.

Auth is opt-in: when ``MEMORY_ADMIN_PASSWORD`` is unset the server runs in the
old localhost mode (no login required). When it is set, every ``/api/*`` route
(except public paths) requires either:

  1. a valid admin session cookie, or
  2. a valid ``Authorization: Bearer mem_…`` API token with the required scope

Config / token-admin routes require an **admin session cookie** only — API
tokens never access them (even with an ``admin`` scope).

Credentials come from environment variables:

    MEMORY_ADMIN_USERNAME   default "admin"
    MEMORY_ADMIN_PASSWORD   plaintext password; enables auth when set
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Optional, Tuple

from .api_tokens import AuthIdentity, TokenStore, client_ip_from_request

COOKIE_NAME = "memory_session"
SESSION_TTL = 60 * 60 * 24 * 7  # 7 days

# Routes that never require auth (liveness, login, auth probe, public docs).
PUBLIC_API_PATHS = {
    "/api/health",
    "/api/login",
    "/api/me",
    "/api/guide",
    "/api/skill-prompt",
    "/api/skill-pack.zip",
}

# Paths that always require admin cookie (never Bearer token).
ADMIN_COOKIE_ONLY_PREFIXES = (
    "/api/config",
    "/api/test",
    "/api/tokens",
    "/api/audit",
    "/api/derive-endpoint",
    "/api/schema",
)


def username() -> str:
    return (os.environ.get("MEMORY_ADMIN_USERNAME", "admin") or "admin").strip()


def _password() -> str:
    return (os.environ.get("MEMORY_ADMIN_PASSWORD", "") or "").strip()


def is_enabled() -> bool:
    return bool(_password())


def trust_proxy() -> bool:
    """Whether to honour ``X-Forwarded-*`` headers from a trusted reverse proxy."""
    return (os.environ.get("MEMORY_TRUST_PROXY", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def public_docs_enabled() -> bool:
    """Whether ``/docs`` and OpenAPI should stay public when auth is on."""
    return (os.environ.get("MEMORY_PUBLIC_DOCS", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


# ── Login rate limiting (per-IP, in-memory) ──────────────────────────────
_LOGIN_MAX_FAILURES = 5
_LOGIN_WINDOW_SECONDS = 15 * 60
_LOGIN_FAILURES: dict = {}  # ip -> list[unix timestamps]


def _prune_failures(ip: str) -> list:
    now = time.time()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    window = [t for t in _LOGIN_FAILURES.get(ip, []) if t > cutoff]
    _LOGIN_FAILURES[ip] = window
    return window


def record_login_failure(ip: str) -> None:
    """Record a failed login attempt for an IP."""
    _LOGIN_FAILURES.setdefault(ip, []).append(time.time())
    _prune_failures(ip)


def login_rate_limited(ip: str) -> bool:
    """True once an IP has exceeded the failure threshold in the window."""
    return len(_prune_failures(ip)) >= _LOGIN_MAX_FAILURES


def clear_login_failures(ip: str) -> None:
    """Reset the failure counter (after a successful login)."""
    _LOGIN_FAILURES.pop(ip, None)


def verify(attempt_user: str, attempt_password: str) -> bool:
    """Constant-time username/password check against the configured admin."""
    if not is_enabled():
        return False
    # compare_digest on two str of different lengths is safe (returns False,
    # no TypeError), so a wrong-length username never raises.
    return hmac.compare_digest(attempt_user or "", username()) and hmac.compare_digest(
        attempt_password or "", _password()
    )


def _signing_key() -> bytes:
    return hashlib.sha256(("memory-session:" + _password()).encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def create_token(user: str) -> str:
    payload = {"user": user, "exp": int(time.time()) + SESSION_TTL}
    body = _b64(json.dumps(payload).encode())
    sig = hmac.new(_signing_key(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(sig)}"


def verify_token(token: str) -> Optional[str]:
    """Return the username if the token is valid and unexpired, else None."""
    try:
        body, sig = token.rsplit(".", 1)
        expected = hmac.new(_signing_key(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64(expected), sig):
            return None
        payload = json.loads(_unb64(body).decode())
        if int(payload.get("exp", 0)) < time.time():
            return None
        return payload.get("user")
    except Exception:  # noqa: BLE001 — any malformed token is simply invalid
        return None


def required_scope(method: str, path: str) -> Optional[str]:
    """Return the scope needed for a route, or None if public / N/A.

    Returns the special marker ``"__admin_cookie__"`` for routes that require
    an admin session (not a Bearer token).
    """
    if path in PUBLIC_API_PATHS:
        return None
    for prefix in ADMIN_COOKIE_ONLY_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return "__admin_cookie__"
    m = (method or "GET").upper()
    if path == "/api/status":
        return "memory:read"  # or admin cookie; any authenticated identity
    if path == "/api/stats" or path.startswith("/api/memories"):
        if m == "GET":
            return "memory:read"
        if m == "POST" and path.rstrip("/").endswith("bulk-delete"):
            return "memory:delete"
        if m == "POST" and path.rstrip("/") == "/api/memories":
            return "memory:write"
        if m == "PATCH":
            return "memory:write"
        if m == "DELETE":
            return "memory:delete"
        return "memory:read"
    # Unknown /api/* → require admin cookie (safe default)
    if path.startswith("/api"):
        return "__admin_cookie__"
    return None

def resolve_identity(request: Any) -> Tuple[Optional[AuthIdentity], Optional[str]]:
    """Resolve admin cookie or Bearer token.

    Returns (identity, error_code) where error_code is None on success/open
    mode, ``"unauthorized"`` or ``"forbidden_ip"`` on failure when auth on.
    """
    if not is_enabled():
        # Open local mode — synthetic admin identity so handlers don't care.
        return AuthIdentity(kind="admin", name="local", scopes=list()), None

    # Prefer Bearer when present (LLM clients).
    auth_header = request.headers.get("authorization") or request.headers.get(
        "Authorization"
    )
    if auth_header and auth_header.lower().startswith("bearer "):
        raw = auth_header[7:].strip()
        ip = client_ip_from_request(request)
        rec = TokenStore().verify(raw, client_ip=ip)
        if not rec:
            # Distinguish IP denial only if the token otherwise looks valid.
            return None, "unauthorized"
        return (
            AuthIdentity(
                kind="token",
                name=rec.name,
                scopes=list(rec.scopes),
                token_id=rec.id,
            ),
            None,
        )

    cookie = request.cookies.get(COOKIE_NAME)
    if cookie:
        user = verify_token(cookie)
        if user:
            return AuthIdentity(kind="admin", name=user, scopes=list()), None

    return None, "unauthorized"


def authorize_request(request: Any) -> Tuple[Optional[AuthIdentity], Optional[str], int]:
    """Full auth check for a request.

    Returns (identity, error_message, http_status). On success error is None
    and status is 200. identity may be a synthetic admin in open mode.
    """
    path = request.url.path
    method = request.method
    scope = required_scope(method, path)
    if scope is None and path in PUBLIC_API_PATHS:
        return None, None, 200

    identity, err = resolve_identity(request)
    if not is_enabled():
        return identity, None, 200

    if err or not identity:
        return None, "Unauthorized", 401

    if scope == "__admin_cookie__":
        if identity.kind != "admin":
            return None, "Forbidden: admin session required", 403
        return identity, None, 200

    if scope and not identity.has_scope(scope):
        return None, f"Forbidden: missing scope {scope}", 403

    return identity, None, 200
