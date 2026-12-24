"""Admin session auth + API token scope checks for the hosted web UI."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

from pymongo.errors import PyMongoError

from ..mongo_db import StoreUnavailable
from .api_tokens import (
    AuthIdentity,
    MANAGEMENT_SCOPES,
    TokenRecord,
    TokenStore,
    client_ip_from_request,
    ip_allowed,
    parse_bearer,
)
from .oauth_store import ACCESS_PREFIX, OAuthTokenStore
from .public_url import mcp_resource, trust_proxy as _trust_proxy
from .users import ROLE_SCOPES, UsersUnavailable, UserStore, user_principal

log = logging.getLogger(__name__)

COOKIE_NAME = "memory_session"
SESSION_TTL = 60 * 60 * 24 * 2
LOGIN_WINDOW_SEC = 15 * 60
LOGIN_MAX_FAILURES = 5
# Mutating /api/memories* methods that are not in the write/delete map.
UNKNOWN_ROUTE_SCOPE = "__unknown_route__"

PUBLIC_API_PATHS = {
    "/api/health", "/api/ready", "/api/login", "/api/me", "/metrics",
    "/api/signup",
}
OPTIONAL_PUBLIC_API_PATHS = {"/api/guide", "/api/skill-prompt", "/api/skill-pack.zip"}
ADMIN_COOKIE_ONLY_PREFIXES = (
    "/api/config", "/api/test", "/api/tokens", "/api/audit",
    "/api/derive-endpoint",
)

_login_lock = threading.Lock()
_login_fails: Dict[str, Tuple[int, float]] = {}


def username() -> str:
    return (os.environ.get("MEMORY_ADMIN_USERNAME", "admin") or "admin").strip()


def _password() -> str:
    return (os.environ.get("MEMORY_ADMIN_PASSWORD", "") or "").strip()


def is_enabled() -> bool:
    return bool(_password())


def public_docs_enabled() -> bool:
    raw = (os.environ.get("MEMORY_PUBLIC_DOCS", "") or "").strip().lower()
    if raw in {"1", "true", "yes"}:
        return True
    if raw in {"0", "false", "no"}:
        return False
    return not is_enabled()


def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    return h in {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}


def open_mode_allows(client_host: str) -> bool:
    """True when a request may proceed while auth is disabled (open mode).

    ``run.py`` refuses public binds, but a raw ``uvicorn … --host 0.0.0.0``
    bypasses that check and the app cannot see the bind host — so the
    middleware denies non-loopback *clients* instead. The TestClient
    sentinel is treated as loopback so the test suite keeps working.
    """
    h = (client_host or "").strip().lower()
    if not h or h == "testclient":
        return True
    if h.startswith("127.") or h.endswith("::1"):
        return True
    return is_loopback_host(h)


def assert_bind_allowed(host: str) -> None:
    if is_loopback_host(host) or is_enabled():
        return
    raise RuntimeError(
        f"Refusing to bind {host} without MEMORY_ADMIN_PASSWORD. "
        "Open mode is localhost-only. Set MEMORY_ADMIN_PASSWORD or bind 127.0.0.1."
    )


def trust_proxy() -> bool:
    return _trust_proxy()


def _sha256(value: str) -> bytes:
    return hashlib.sha256((value or "").encode("utf-8")).digest()


def _const_eq(left: str, right: str) -> bool:
    return hmac.compare_digest(_sha256(left), _sha256(right))


def verify(attempt_user: str, attempt_password: str) -> bool:
    """True if the credentials match the env admin OR a stored user account."""
    if not is_enabled():
        return False
    if _const_eq(attempt_user or "", username()) and _const_eq(
        attempt_password or "", _password()
    ):
        return True
    try:
        return UserStore().verify(attempt_user or "", attempt_password or "") is not None
    except UsersUnavailable:
        return False


def user_role(attempt_user: str) -> Optional[str]:
    """Role for a session user: admin for the env admin, else the stored role."""
    if _const_eq(attempt_user or "", username()):
        return "admin"
    try:
        u = UserStore().get(attempt_user or "")
    except UsersUnavailable:
        return None
    if u and not u.disabled:
        return u.role
    return None


def _shared_throttle_collection():
    from ..mongo_db import StoreUnavailable, ensure_once, get_db

    try:
        db = get_db()
    except StoreUnavailable:
        return None
    try:
        return ensure_once(
            "auth_throttles_ttl",
            lambda shared_db: shared_db["auth_throttles"].create_index("expires_at", expireAfterSeconds=0),
            raise_on_error=True,
        )["auth_throttles"]
    except Exception as exc:  # noqa: BLE001
        raise StoreUnavailable("MongoDB could not initialize authentication throttle retention") from exc


def _throttle_key(kind: str, ip: str) -> str:
    return hashlib.sha256(f"{kind}:{ip or 'unknown'}".encode("utf-8")).hexdigest()


def _shared_limited(kind: str, ip: str, maximum: int) -> Optional[bool]:
    from ..mongo_db import StoreUnavailable

    coll = _shared_throttle_collection()
    if coll is None:
        return None
    from datetime import datetime, timezone

    try:
        now = datetime.now(timezone.utc)
        doc = coll.find_one({"_id": _throttle_key(kind, ip), "expires_at": {"$gt": now}})
        return bool(doc and int(doc.get("count", 0)) >= maximum)
    except Exception as exc:  # noqa: BLE001
        raise StoreUnavailable("MongoDB is unavailable for authentication throttling") from exc


def _shared_record(kind: str, ip: str, window: int) -> bool:
    coll = _shared_throttle_collection()
    if coll is None:
        return False
    from datetime import datetime, timedelta, timezone
    from pymongo.errors import DuplicateKeyError

    now = datetime.now(timezone.utc)
    key = _throttle_key(kind, ip)
    query = {"_id": key, "expires_at": {"$gt": now}}
    try:
        doc = coll.find_one_and_update(query, {"$inc": {"count": 1}}, return_document=True)
        if doc is not None:
            return True
        expiry = now + timedelta(seconds=window)
        expired = coll.find_one_and_update(
            {"_id": key, "expires_at": {"$lte": now}},
            {"$set": {"count": 1, "expires_at": expiry}},
        )
        if expired is not None:
            return True
        try:
            coll.insert_one({"_id": key, "count": 1, "expires_at": expiry})
        except DuplicateKeyError:
            coll.find_one_and_update(query, {"$inc": {"count": 1}})
        return True
    except Exception as exc:  # noqa: BLE001
        from ..mongo_db import StoreUnavailable
        raise StoreUnavailable("MongoDB is unavailable for authentication throttling") from exc


def _user_access_fields(attempt_user: str, role: str) -> Optional[Dict[str, Any]]:
    """Load current user grants; management privileges never come from role alone."""
    if role == "admin":
        return {
            "permissions": sorted(MANAGEMENT_SCOPES),
            "workspace_access": "all",
            "allowed_workspaces": [],
        }
    try:
        user = UserStore().get(attempt_user or "")
    except UsersUnavailable:
        return None
    if user is None or user.disabled:
        return None
    return {
        "permissions": list(user.permissions or []),
        "workspace_access": user.workspace_access,
        "allowed_workspaces": list(user.allowed_workspaces or []),
    }


def login_rate_limited(ip: str) -> bool:
    shared = _shared_limited("login", ip, LOGIN_MAX_FAILURES)
    if shared is not None:
        return shared
    key = ip or "unknown"
    now = time.time()
    with _login_lock:
        count, start = _login_fails.get(key, (0, now))
        return now - start <= LOGIN_WINDOW_SEC and count >= LOGIN_MAX_FAILURES


def record_login_failure(ip: str) -> None:
    if _shared_record("login", ip, LOGIN_WINDOW_SEC):
        return
    key = ip or "unknown"
    now = time.time()
    with _login_lock:
        count, start = _login_fails.get(key, (0, now))
        _login_fails[key] = (1, now) if now - start > LOGIN_WINDOW_SEC else (count + 1, start)


def clear_login_failures(ip: str) -> None:
    from ..mongo_db import StoreUnavailable

    coll = _shared_throttle_collection()
    if coll is not None:
        try:
            coll.delete_one({"_id": _throttle_key("login", ip)})
        except Exception as exc:  # noqa: BLE001
            raise StoreUnavailable("MongoDB is unavailable for authentication throttling") from exc
    with _login_lock:
        _login_fails.pop(ip or "unknown", None)


def reset_login_limiter_for_tests() -> None:
    with _login_lock:
        _login_fails.clear()


_signup_lock = threading.Lock()
_signup_fails: Dict[str, Tuple[int, float]] = {}
SIGNUP_WINDOW_SEC = 15 * 60
SIGNUP_MAX_PER_WINDOW = 5


def signup_rate_limited(ip: str) -> bool:
    shared = _shared_limited("signup", ip, SIGNUP_MAX_PER_WINDOW)
    if shared is not None:
        return shared
    key = ip or "unknown"
    now = time.time()
    with _signup_lock:
        count, start = _signup_fails.get(key, (0, now))
        return now - start <= SIGNUP_WINDOW_SEC and count >= SIGNUP_MAX_PER_WINDOW


def record_signup_attempt(ip: str) -> None:
    if _shared_record("signup", ip, SIGNUP_WINDOW_SEC):
        return
    key = ip or "unknown"
    now = time.time()
    with _signup_lock:
        count, start = _signup_fails.get(key, (0, now))
        _signup_fails[key] = (1, now) if now - start > SIGNUP_WINDOW_SEC else (count + 1, start)


def reset_signup_limiter_for_tests() -> None:
    with _signup_lock:
        _signup_fails.clear()


def _signing_key() -> bytes:
    extra = (os.environ.get("MEMORY_SESSION_SECRET", "") or "").strip()
    return hashlib.sha256(("memory-session:" + _password() + ":" + extra).encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _principal(user: str) -> Optional[str]:
    if user == username():
        return "bootstrap:" + user
    return user_principal(user)


def create_token(user: str) -> str:
    now = int(time.time())
    payload = {"user": user, "principal": _principal(user), "iat": now, "exp": now + SESSION_TTL}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(_signing_key(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(sig)}"


def verify_token(token: str) -> Optional[str]:
    try:
        body, sig = token.rsplit(".", 1)
        expected = hmac.new(_signing_key(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64(expected), sig):
            return None
        payload = json.loads(_unb64(body).decode())
        if int(payload.get("exp", 0)) < time.time():
            return None
        principal = _principal(payload["user"])
        if not principal or payload.get("principal") != principal:
            return None
        return payload["user"]
    except Exception:
        return None


def required_scope(method: str, path: str) -> Optional[str]:
    if path in PUBLIC_API_PATHS:
        return None
    if path in OPTIONAL_PUBLIC_API_PATHS and public_docs_enabled():
        return None
    for prefix in ADMIN_COOKIE_ONLY_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return "__admin_cookie__"
    m = (method or "GET").upper()
    if path == "/api/logout" and m == "POST":
        # Any signed-in principal must be able to clear its own session.
        return "__authenticated__"
    if path.startswith("/api/capture/"):
        return "memory:write"
    if path.startswith("/api/collaboration/"):
        action = path.rsplit("/", 1)[-1]
        if action in {"bootstrap", "invite", "remove", "simulate"}:
            return "workspace:manage"
        if action in {"accept", "read", "search", "export"}:
            return "memory:read"
        return "memory:delete" if action == "delete" else "memory:write"
    if path.startswith("/api/quality/"):
        return "memory:read" if m == "GET" else "memory:write"
    if path in {"/api/context/audit", "/api/onboard", "/api/templates", "/api/today", "/api/digest", "/api/digest/schedule", "/api/digest/due"}:
        return "memory:read"
    if path in {"/api/context/feedback", "/api/records"}:
        return "memory:write"
    if path == "/api/handoffs" or path.startswith("/api/handoffs/"):
        return "memory:read" if m == "GET" or path.endswith("/resume") else "memory:write"
    if path == "/api/context" and m == "POST":
        return "memory:read"
    if path == "/api/schema":
        # Static form metadata (types/scopes/field labels) — non-secret, needed
        # by the UI for token sessions.
        return "memory:read"
    if path == "/api/status" or path == "/api/metrics":
        return "memory:read"
    if path == "/api/stats" or path.startswith("/api/memories"):
        if m == "GET":
            return "memory:read"
        p = path.rstrip("/")
        if m == "POST" and p == "/api/memories/batch":
            return "memory:read"
        if m == "POST" and p.endswith("bulk-delete"):
            return "memory:delete"
        if m == "POST" and p.endswith("purge-archived"):
            return "memory:delete"
        if m == "POST" and (
            p == "/api/memories"
            or p == "/api/memories/merge"
            or p.endswith("/archive")
            or p.endswith("/unarchive")
            or p.endswith("bulk-archive")
            or p.endswith("bulk-unarchive")
            or p.endswith("bulk-edit")
            or p.endswith("/restore")
            or p.endswith("/link")
            or p.endswith("/unlink")
        ):
            return "memory:write"
        if m == "PATCH":
            return "memory:write"
        if m == "DELETE":
            return "memory:delete"
        return UNKNOWN_ROUTE_SCOPE
    if path == "/api/graph" and m == "GET":
        return "memory:read"
    if path == "/api/tags" and m in {"GET", "POST"}:
        return "memory:read" if m == "GET" else "tag:manage"
    if path.startswith("/api/tags/"):
        if m == "GET":
            return "memory:read"
        if m == "PATCH":
            return "tag:manage"
        if m == "POST":
            return "memory:write"
    if path == "/api/workspaces" or path.startswith("/api/workspaces/"):
        return "memory:read"
    if path == "/api/views" or path.startswith("/api/views/"):
        return "memory:read"
    if path == "/api/organization":
        return "memory:read"
    # Public client docs (Bearer). Still optionally public when MEMORY_PUBLIC_DOCS=1.
    if path in {"/api/guide", "/api/skill-prompt", "/api/skill-pack.zip"} or path.startswith("/api/skill-prompt"):
        return "memory:read"
    # Remote Streamable HTTP MCP (Bearer). Initialize / tools/list need read;
    # tools/call may escalate via mcp_tool_scope() after the body is read.
    if path == "/api/mcp" or path.startswith("/api/mcp/"):
        return "memory:read"
    if path.startswith("/api"):
        return "__admin_cookie__"
    return None


def required_scope_policy(method: str, path: str) -> Tuple[str, ...]:
    """Capabilities required for a route; alternatives are OR, not additive."""
    if (method.upper(), path) in {
        ("POST", "/api/capture/drafts"), ("POST", "/api/capture/extract"),
        ("GET", "/api/capture/pair"),
    }:
        return ("memory:write", "capture:write")
    if (method or "GET").upper() == "POST" and path in {
        "/api/tags/rename", "/api/tags/delete",
    }:
        # Compatibility routes: tag managers can maintain tags, while existing
        # memory writers retain their historical access during this release.
        return ("memory:write", "tag:manage")
    if (method or "GET").upper() == "POST" and (path == "/api/tags" or path == "/api/tags/remove"):
        return ("tag:manage",)
    scope = required_scope(method, path)
    return (scope,) if scope else ()


# MCP tools that mutate state — enforced on tools/call after memory:read gate.
MCP_WRITE_TOOLS = frozenset(
    {
        "memory_store",
        "memory_feedback",
        "memory_handoff_save",
        "memory_handoff_complete",
        "memory_record",
        "memory_update",
        "memory_archive",
        "memory_unarchive",
    }
)
MCP_DELETE_TOOLS = frozenset({"memory_delete"})
MCP_ORGANIZATION_TOOL_SCOPES = {
    "memory_workspace_create": "workspace:manage",
    "memory_workspace_update": "workspace:manage",
    "memory_workspace_archive": "workspace:manage",
    "memory_workspace_remove": "workspace:manage",
    "memory_tag_create": "tag:manage",
    "memory_tag_update": "tag:manage",
    "memory_tag_remove": "tag:manage",
}

# Strictest memory-operation scope wins for the legacy singular helper.
_SCOPE_RANK = {"memory:write": 1, "memory:delete": 2}


def _single_mcp_tool_scopes(frame: Any) -> set[str]:
    """Extra capabilities for one JSON-RPC tools/call object."""
    if not isinstance(frame, dict) or frame.get("method") != "tools/call":
        return set()
    params = frame.get("params") or {}
    if not isinstance(params, dict):
        return set()
    name = str(params.get("name") or "").strip()
    required = set()
    if name in MCP_DELETE_TOOLS:
        required.add("memory:delete")
    if name in MCP_WRITE_TOOLS:
        required.add("memory:write")
    organization_scope = MCP_ORGANIZATION_TOOL_SCOPES.get(name)
    if organization_scope:
        required.add(organization_scope)
    return required


def mcp_tool_scopes(body: bytes) -> set[str]:
    """Return every additional capability required by a JSON-RPC body/batch."""
    if not body:
        return set()
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001 — non-JSON frames fall through to transport
        return set()
    frames = data if isinstance(data, list) else [data]
    needed: set[str] = set()
    for frame in frames:
        needed.update(_single_mcp_tool_scopes(frame))
    return needed


def mcp_tool_scope(body: bytes) -> Optional[str]:
    """Extra Bearer scope for an MCP JSON-RPC body, or None if read is enough.

    ``initialize``, ``tools/list``, and read-only ``tools/call`` names stay at
    ``memory:read`` (already required by ``required_scope`` for ``/api/mcp``).
    Mutating tool calls escalate to ``memory:write`` / ``memory:delete``.

    A batch is an array of objects. It must be checked as a whole: if any
    element calls a mutating tool, the strictest scope it needs applies to the
    entire request. Otherwise a write/delete tool could hide inside a batch
    that only looks like a read to the path-level gate.
    """
    if not body:
        return None
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001 — non-JSON MCP frames fall through to transport
        return None
    required = mcp_tool_scopes(body)
    return max(required & {"memory:write", "memory:delete"}, key=lambda scope: _SCOPE_RANK[scope], default=None)


def _oauth_resource(request: Any) -> str:
    """Canonical MCP resource URL for OAuth token audience checks."""
    return mcp_resource(request)


def _token_record(token_id: str) -> Optional[TokenRecord]:
    """Token lookup for auth decisions; ``None`` (deny) when Mongo is unavailable."""
    try:
        return TokenStore().get(token_id)
    except (StoreUnavailable, PyMongoError):
        log.warning("auth: token store unavailable", exc_info=True)
        return None


def resolve_identity(request: Any) -> Tuple[Optional[AuthIdentity], Optional[str]]:
    if not is_enabled():
        return AuthIdentity(kind="admin", name="local", scopes=list()), None
    auth_header = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        raw = auth_header[7:].strip()
        ip = client_ip_from_request(request)
        rec = TokenStore().verify(raw, client_ip=ip)
        if rec:
            return (
                AuthIdentity(
                    kind="token",
                    name=rec.name,
                    scopes=list(rec.scopes),
                    token_id=rec.id,
                    capture_actor=rec.capture_actor,
                    memory_access=rec.memory_access,
                    allowed_projects=list(rec.allowed_projects or []),
                    allowed_tags=list(rec.allowed_tags or []),
                    allowed_memory_scopes=list(rec.allowed_memory_scopes or []),
                    scope_acl=bool(rec.scope_acl),
                    workspace_access=rec.workspace_access,
                    allowed_workspaces=list(rec.allowed_workspaces or []),
                    allowed_tag_slugs=list(rec.allowed_tag_slugs or []),
                ),
                None,
            )
        oauth_token = (
            OAuthTokenStore().verify_access(raw, resource=_oauth_resource(request))
            if raw.startswith(ACCESS_PREFIX)
            else None
        )
        if oauth_token:
            if oauth_token.source_token_id:
                # API tokens are independent principals. Revalidate the live
                # source token, but never intersect its grants with the role of
                # the user who happened to create/own it.
                source = _token_record(oauth_token.source_token_id)
                if source is None or source.status != "active":
                    return None, "unauthorized"
                ip = client_ip_from_request(request)
                if not ip_allowed(ip or "0.0.0.0", source.allowed_ips):
                    return None, "forbidden_ip"
                scopes = [s for s in oauth_token.scopes if s in source.scopes]
                if not scopes:
                    return None, "unauthorized"
                return (
                    AuthIdentity(
                        kind="oauth",
                        name=source.name,
                        scopes=scopes,
                        token_id=source.id,
                        memory_access=source.memory_access,
                        allowed_projects=list(source.allowed_projects or []),
                        allowed_tags=list(source.allowed_tags or []),
                        allowed_memory_scopes=list(source.allowed_memory_scopes or []),
                        scope_acl=bool(source.scope_acl),
                        workspace_access=source.workspace_access,
                        allowed_workspaces=list(source.allowed_workspaces or []),
                        allowed_tag_slugs=list(source.allowed_tag_slugs or []),
                    ),
                    None,
                )
            role = user_role(oauth_token.subject)
            if not role:
                return None, "unauthorized"
            access_fields = _user_access_fields(oauth_token.subject, role)
            if access_fields is None:
                return None, "unauthorized"
            permitted_scopes = list(ROLE_SCOPES.get(role, [])) + list(access_fields.get("permissions") or [])
            scopes = [s for s in permitted_scopes if s in oauth_token.scopes]
            return (
                AuthIdentity(
                    kind="oauth",
                    name=oauth_token.subject,
                    scopes=scopes,
                    owner_key=None if role == "admin" else f"oauth:{oauth_token.subject}",
                    memory_access="all" if role == "admin" else "own",
                    **access_fields,
                ),
                None,
            )
        parsed = parse_bearer(raw)
        if parsed:
            existing = _token_record(parsed[0])
            if existing and existing.status == "active" and existing.allowed_ips:
                if not ip or not ip_allowed(ip, existing.allowed_ips):
                    return None, "forbidden_ip"
        return None, "unauthorized"
    cookie = request.cookies.get(COOKIE_NAME)
    if cookie:
        user = verify_token(cookie)
        if user:
            role = user_role(user)
            if role:
                access_fields = _user_access_fields(user, role)
                if access_fields is None:
                    return None, "unauthorized"
                scopes = list(ROLE_SCOPES.get(role, ["memory:read"]))
                return (
                    AuthIdentity(
                        kind="admin" if role == "admin" else "user",
                        name=user,
                        principal_id=_principal(user),
                        scopes=scopes,
                        memory_access="all",
                        **access_fields,
                    ),
                    None,
                )
    return None, "unauthorized"


def authorize_request(request: Any) -> Tuple[Optional[AuthIdentity], Optional[str], int]:
    path = request.url.path
    method = request.method
    policy = required_scope_policy(method, path)
    scope = policy[0] if policy else None
    if scope == UNKNOWN_ROUTE_SCOPE:
        return None, "Unknown API route", 400
    if not policy and (
        path in PUBLIC_API_PATHS
        or (path in OPTIONAL_PUBLIC_API_PATHS and public_docs_enabled())
    ):
        return None, None, 200
    identity, err = resolve_identity(request)
    if not is_enabled():
        return identity, None, 200
    if err == "forbidden_ip":
        return None, "Forbidden: client IP not allowed for this token", 403
    if err or not identity:
        return None, "Unauthorized", 401
    if scope == "__authenticated__":
        return identity, None, 200
    if scope == "__admin_cookie__":
        if identity.kind != "admin":
            return None, "Forbidden: admin session required", 403
        return identity, None, 200
    if policy and not any(identity.has_scope(required) for required in policy):
        if len(policy) == 1:
            message = f"Forbidden: missing scope {policy[0]}"
        else:
            message = "Forbidden: missing one of scopes " + " or ".join(policy)
        return None, message, 403
    return identity, None, 200
