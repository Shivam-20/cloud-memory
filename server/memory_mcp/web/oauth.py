"""Built-in OAuth 2.1 authorization server for remote MCP clients.

This module is intentionally self-contained: it reuses the existing user store
for credentials and roles, and issues opaque access/refresh tokens that the
web middleware can verify without a database round-trip to the API token store.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import audit, auth
from .api_tokens import TokenStore, client_ip_from_request
from .oauth_store import (
    ACCESS_PREFIX,
    CODE_PREFIX,
    REFRESH_PREFIX,
    DEFAULT_ACCESS_TTL,
    DEFAULT_CODE_TTL,
    DEFAULT_REFRESH_TTL,
    OAuthTokenStore,
    pkce_challenge,
)
from .public_url import mcp_resource as _resource, public_base_url as _base_url
from .users import ROLE_SCOPES

router = APIRouter()

_log = logging.getLogger("memory_mcp.web.oauth")

OAUTH_DEFAULT_SCOPES = ("memory:read", "memory:write", "memory:delete")
SCOPES = (*OAUTH_DEFAULT_SCOPES, "workspace:manage", "tag:manage")
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0:0:0:0:0:0:0:1"}

# Published callbacks of the hosted assistants, matched on the whole URL so no
# other page on those sites can receive a code. Other HTTPS clients still need
# MEMORY_OAUTH_ALLOWED_REDIRECT_ORIGINS.
#   https://claude.com/docs/connectors/building/authentication
#   https://developers.openai.com/apps-sdk/build/auth
KNOWN_CLIENT_REDIRECTS = (
    re.compile(r"https://claude\.ai/api/mcp/auth_callback"),
    re.compile(r"https://chatgpt\.com/connector_platform_oauth_redirect"),
    re.compile(r"https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]+"),
)

# Anonymous dynamic-client registrations get their own fixed-window bucket so
# they stay throttled even when the general API limiter is disabled.
REGISTER_LIMIT = 10
REGISTER_WINDOW_SEC = 60.0
_register_lock = threading.Lock()
_register_hits: Dict[str, Tuple[int, float]] = {}


def reset_register_limiter_for_tests() -> None:
    with _register_lock:
        _register_hits.clear()


def _register_allowed(ip: str) -> bool:
    now = time.time()
    with _register_lock:
        count, start = _register_hits.get(ip, (0, now))
        if now - start >= REGISTER_WINDOW_SEC:
            count, start = 0, now
        count += 1
        _register_hits[ip] = (count, start)
        if len(_register_hits) > 1024:
            for key in [
                k
                for k, (_n, s) in _register_hits.items()
                if now - s >= REGISTER_WINDOW_SEC
            ]:
                del _register_hits[key]
        return count <= REGISTER_LIMIT


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        return max(1, int(raw)) if raw else default
    except ValueError:
        return default


# Token-endpoint abuse control: failures are tracked per (IP, client_id) pair
# so a shared-NAT IP is never punished for one bad client. In-memory only —
# this is friction, not a security boundary; family revocation is the boundary.
TOKEN_FAILURE_LIMIT = 10
TOKEN_FAILURE_WINDOW_SEC = 600.0
TOKEN_LOCKOUT_SEC = 600.0
_token_lock = threading.Lock()
_token_failures: Dict[Tuple[str, str], List[float]] = {}
_token_locks: Dict[Tuple[str, str], float] = {}


def reset_token_limiter_for_tests() -> None:
    with _token_lock:
        _token_failures.clear()
        _token_locks.clear()


def _token_lockout_remaining(ip: str, client_id: str) -> int:
    now = time.time()
    with _token_lock:
        for key in [k for k, until in _token_locks.items() if now >= until]:
            del _token_locks[key]
            _token_failures.pop(key, None)
        until = _token_locks.get((ip, client_id), 0.0)
        if now < until:
            return int(until - now) + 1
        return 0


def _token_failure(ip: str, client_id: str) -> int:
    """Record an invalid-grant failure; returns lockout seconds if this
    failure tripped the lock (0 otherwise)."""
    now = time.time()
    key = (ip, client_id)
    with _token_lock:
        hits = [t for t in _token_failures.get(key, []) if now - t < TOKEN_FAILURE_WINDOW_SEC]
        hits.append(now)
        _token_failures[key] = hits
        if len(hits) >= TOKEN_FAILURE_LIMIT:
            _token_locks[key] = now + TOKEN_LOCKOUT_SEC
            _token_failures[key] = []
            return int(TOKEN_LOCKOUT_SEC)
        return 0


def _token_success(ip: str, client_id: str) -> None:
    key = (ip, client_id)
    with _token_lock:
        _token_failures.pop(key, None)
        _token_locks.pop(key, None)


def _canonical(value: Optional[str]) -> str:
    return (value or "").strip().rstrip("/")


def oauth_challenge(base_url: str) -> str:
    """WWW-Authenticate header that starts MCP OAuth discovery."""
    return (
        'Bearer realm="memory", '
        f'resource_metadata="{base_url.rstrip("/")}/.well-known/oauth-protected-resource", '
        f'scope="{" ".join(SCOPES)}"'
    )


def _protected_metadata(request: Request) -> Dict[str, Any]:
    base = _base_url(request)
    return {
        "resource": _resource(request),
        "authorization_servers": [base],
        "scopes_supported": list(SCOPES),
        "bearer_methods_supported": ["header"],
    }


def _server_metadata(request: Request) -> Dict[str, Any]:
    base = _base_url(request)
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "scopes_supported": list(SCOPES),
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "client_id_metadata_document_supported": False,
        # RFC 9207: every authorization response carries a matching ``iss``.
        "authorization_response_iss_parameter_supported": True,
    }


async def _params(request: Request) -> Dict[str, Any]:
    """Accept form posts (MCP clients) and JSON posts (tests / tooling)."""
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001 — malformed JSON is an OAuth error below
            return {}
        return data if isinstance(data, dict) else {}
    form = await request.form()
    return dict(form)


def _redirect_uris(raw: Any) -> List[str]:
    if isinstance(raw, list):
        values = [str(v).strip() for v in raw]
    elif isinstance(raw, str):
        text = raw.strip()
        try:
            parsed = json.loads(text)
            values = [str(v).strip() for v in parsed] if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            values = [v.strip() for v in text.replace("\n", ",").split(",")]
    else:
        values = []
    return [v for v in values if v]


def _valid_redirect(uri: str, request: Request) -> bool:
    try:
        parts = urllib.parse.urlsplit(uri)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not parts.scheme or not parts.netloc or parts.fragment or parts.username or parts.password:
        return False
    if parts.scheme == "http" and host in LOOPBACK_HOSTS:
        return True
    if parts.scheme != "https":
        return False
    if any(pattern.fullmatch(uri) for pattern in KNOWN_CLIENT_REDIRECTS):
        return True
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    if origin == _base_url(request).lower():
        return True
    allowed = {
        item.strip().rstrip("/").lower()
        for item in (os.environ.get("MEMORY_OAUTH_ALLOWED_REDIRECT_ORIGINS") or "").split(",")
        if item.strip()
    }
    return origin in allowed


def _redirect_registered(uri: str, registered: List[str]) -> bool:
    """Exact match, except loopback HTTP ignores the port (RFC 8252 7.3):
    native apps such as Claude Code listen on a new port for each sign-in."""
    if uri in registered:
        return True

    def portless(value: str) -> Optional[Tuple[str, str, str]]:
        try:
            parts = urllib.parse.urlsplit(value)
            parts.port  # noqa: B018 - raises ValueError on a malformed port
        except ValueError:
            return None
        host = (parts.hostname or "").lower()
        if parts.scheme != "http" or host not in LOOPBACK_HOSTS:
            return None
        if parts.username or parts.password or parts.fragment:
            return None
        return host, parts.path, parts.query

    wanted = portless(uri)
    return wanted is not None and any(portless(item) == wanted for item in registered)


def _authorization_response(redirect_uri: str, issuer: str, state: str, **values: str) -> str:
    """Redirect URL for a success or error response, always including ``iss``."""
    parts = urllib.parse.urlsplit(redirect_uri)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query.extend(values.items())
    if state:
        query.append(("state", state))
    query.append(("iss", issuer))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), "")
    )


def _page(body: str, status: int = 200) -> HTMLResponse:
    """HTML that takes credentials must never be framed by another site."""
    return HTMLResponse(
        body,
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
        },
    )


def _invalid_authorize(request: Request) -> Any:
    """People land here from another app, so give browsers a readable page."""
    if "text/html" in (request.headers.get("accept") or "").lower():
        return _html_error(
            "This sign-in link is no longer valid. Remove the memory connector "
            "in the app you came from, add it again, and retry."
        )
    return _error("invalid_request", "Invalid client, redirect URI, PKCE or scope")


def _error(error: str, description: str, status: int = 400, headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"ok": False, "error": error, "error_description": description},
        headers={"Cache-Control": "no-store", **(headers or {})},
    )


def _deny_token(ip: str, client_id: str, reason: str) -> JSONResponse:
    """Log an invalid-grant token failure (no secrets) and record it; the
    10th failure inside the window trips a 10-minute lockout for the pair."""
    lockout = _token_failure(ip, client_id)
    if lockout:
        _log.warning(
            "oauth token lockout tripped client_id=%s ip=%s (%s)", client_id, ip, reason
        )
        return _error(
            "too_many_requests",
            "Too many failed token requests; try again later",
            status=429,
            headers={"Retry-After": str(lockout)},
        )
    _log.info("oauth token invalid_grant client_id=%s ip=%s (%s)", client_id, ip, reason)
    return _error("invalid_grant", "Invalid or expired grant")


def _html_error(message: str, status: int = 400) -> HTMLResponse:
    body = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Sign-in failed · Memory</title>"
        "<style>"
        ":root{--bg:#0b0f19;--card:#111827;--border:#374151;--text:#f9fafb;--muted:#9ca3af;--err:#ef4444}"
        "@media(prefers-color-scheme:light){:root{--bg:#f8fafc;--card:#ffffff;--border:#e2e8f0;--text:#0f172a;--muted:#64748b;--err:#dc2626}}"
        "body{font:15px -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:var(--bg);color:var(--text);"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:1rem}"
        ".card{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:2rem;max-width:26rem;width:100%;"
        "box-shadow:0 10px 25px rgba(0,0,0,.15);text-align:center}"
        "h1{font-size:1.25rem;margin:0 0 .5rem;color:var(--err)}"
        "p{color:var(--muted);margin:0 0 1.5rem;line-height:1.5}"
        ".btn{display:inline-block;padding:.6rem 1.2rem;background:#4f46e5;color:#fff;border-radius:8px;text-decoration:none;font-weight:500}"
        "</style></head><body><div class='card'>"
        "<h1>Sign-in failed</h1>"
        f"<p>{html.escape(message)}</p>"
        "<a href='javascript:history.back()' class='btn'>Go back</a>"
        "</div></body></html>"
    )
    return _page(body, status)


def _login_html(
    fields: Dict[str, str],
    scopes: List[str],
    client_name: str,
    error: Optional[str] = None,
    active_tab: str = "password",
) -> str:
    hidden = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(str(v))}">'
        for k, v in fields.items()
        if k not in {"username", "password", "token", "auth_mode"}
    )
    scope_meta = {
        "memory:read": ("Read & Search", "Search, filter, and read your memories"),
        "memory:write": ("Store & Update", "Save new memories and update existing ones"),
        "memory:delete": ("Delete & Archive", "Archive or permanently delete memories"),
        "workspace:manage": ("Manage Workspaces", "Create and manage workspace definitions and membership settings; does not grant memory write access"),
        "tag:manage": ("Manage Tags", "Create and manage the tag registry; does not grant memory write access"),
    }
    scope_rows = []
    for s in scopes:
        title, desc = scope_meta.get(s, (s, "Access memory data"))
        scope_rows.append(
            f'<div class="scope-row">'
            f'<div class="scope-check">'
            f'<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3">'
            f'<polyline points="20 6 9 17 4 12"></polyline></svg></div>'
            f'<div class="scope-body">'
            f'<div class="scope-title">{html.escape(title)} <code class="scope-code">{html.escape(s)}</code></div>'
            f'<div class="scope-desc">{html.escape(desc)}</div>'
            f'</div></div>'
        )
    scope_items = "".join(scope_rows)

    redirect_uri = str(fields.get("redirect_uri") or "")
    state = str(fields.get("state") or "")
    if redirect_uri:
        deny_url = _authorization_response(
            redirect_uri,
            str(fields.get("resource") or "").removesuffix("/api/mcp"),
            state,
            error="access_denied",
            error_description="User denied authorization",
        )
    else:
        deny_url = "javascript:history.back()"

    # client_name is chosen by whoever registered the client; the destination
    # is what actually receives access, so always show it.
    return_host = (urllib.parse.urlsplit(redirect_uri).hostname or "").lower()
    destination = "an app on this computer" if return_host in LOOPBACK_HOSTS else return_host

    error_box = ""
    if error:
        error_box = (
            f'<div class="alert alert-error" role="alert">'
            f'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'
            f'<circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line>'
            f'<line x1="12" y1="16" x2="12.01" y2="16"></line></svg>'
            f'<span>{html.escape(error)}</span>'
            f'</div>'
        )

    is_token_active = active_tab == "token"
    password_hidden = ' style="display:none;"' if is_token_active else ""
    token_hidden = "" if is_token_active else ' style="display:none;"'

    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Sign in to memory</title><style>"
        "*{box-sizing:border-box;margin:0;padding:0}"
        ":root{"
        "--bg:#0b0f19;--card:#111827;--card-border:rgba(99,102,241,0.25);"
        "--text:#f9fafb;--muted:#9ca3af;--accent:#5145cd;--accent-hover:#6257d8;--accent-text:#aaa2ff;--accent-glow:rgba(99,102,241,0.35);"
        "--scope-bg:rgba(15,23,42,0.7);--scope-border:#1e293b;--input-bg:rgba(15,23,42,0.6);--input-border:#334155;"
        "--input-focus:#6366f1;--tab-bg:rgba(15,23,42,0.8);--tab-active-bg:#1e293b;--err-bg:rgba(239,68,68,0.12);"
        "--err-border:rgba(239,68,68,0.3);--err-text:#fca5a5;--cancel:#94a3b8"
        "}"
        "@media(prefers-color-scheme:light){:root{"
        "--bg:#f8fafc;--card:#ffffff;--card-border:#e2e8f0;--text:#0f172a;--muted:#64748b;--accent:#5145cd;--accent-text:#5145cd;"
        "--accent-hover:#4338ca;--accent-glow:rgba(79,70,229,0.2);--scope-bg:#f8fafc;--scope-border:#e2e8f0;"
        "--input-bg:#ffffff;--input-border:#cbd5e1;--input-focus:#4f46e5;--tab-bg:#f1f5f9;--tab-active-bg:#ffffff;"
        "--err-bg:#fef2f2;--err-border:#fecaca;--err-text:#b91c1c;--cancel:#64748b"
        "}}"
        "body{font:15px -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:var(--bg);"
        "background-image:radial-gradient(circle at 50% 0%,rgba(99,102,241,0.15) 0%,transparent 70%);"
        "color:var(--text);min-height:100vh;display:flex;align-items:center;justify-content:center;padding:1.5rem 1rem}"
        ".auth-wrap{width:100%;max-width:440px}"
        ".auth-card{background:var(--card);border:1px solid var(--card-border);border-radius:18px;padding:2.25rem 2rem;"
        "box-shadow:0 20px 40px -15px rgba(0,0,0,0.35);backdrop-filter:blur(12px)}"
        ".brand-line{display:flex;align-items:center;gap:12px;margin-bottom:1.25rem}"
        ".brand-logo{width:42px;height:42px;flex-shrink:0}"
        ".brand-title{font-size:1.15rem;font-weight:700;letter-spacing:-0.02em}"
        ".brand-badge{font-size:0.7rem;text-transform:uppercase;font-weight:600;padding:2px 7px;"
        "background:var(--accent);color:#fff;border-radius:999px;margin-left:auto;letter-spacing:0.04em}"
        "h1.auth-heading{font-size:1.45rem;font-weight:700;letter-spacing:-0.02em;margin-bottom:0.4rem;line-height:1.25}"
        ".auth-sub{color:var(--muted);font-size:0.92rem;line-height:1.45;margin-bottom:1.25rem}"
        ".auth-dest{color:var(--muted);font-size:0.85rem;margin:-0.75rem 0 1.25rem}.auth-dest strong{color:var(--text)}"
        ".btn-submit:focus-visible,.tab-btn:focus-visible,.link-cancel:focus-visible{outline:2px solid var(--accent-text);outline-offset:2px}"
        ".client-name{color:var(--text);font-weight:600;background:rgba(99,102,241,0.12);padding:2px 6px;border-radius:4px}"
        ".scopes-panel{background:var(--scope-bg);border:1px solid var(--scope-border);border-radius:12px;padding:0.85rem 1rem;margin-bottom:1.5rem}"
        ".scopes-header{font-size:0.75rem;text-transform:uppercase;font-weight:600;color:var(--muted);letter-spacing:0.05em;margin-bottom:0.5rem}"
        ".scope-row{display:flex;align-items:flex-start;gap:10px;margin-bottom:0.5rem}"
        ".scope-row:last-child{margin-bottom:0}"
        ".scope-check{width:18px;height:18px;border-radius:50%;background:rgba(34,197,94,0.15);color:#22c55e;"
        "display:flex;align-items:center;justify-content:center;flex-shrink:0;margin-top:1px}"
        ".scope-title{font-size:0.88rem;font-weight:600;line-height:1.3}"
        ".scope-code{font-family:ui-monospace,SFMono-Regular,monospace;font-size:0.75rem;color:var(--accent-text);"
        "background:rgba(99,102,241,0.1);padding:1px 4px;border-radius:3px;margin-left:4px}"
        ".scope-desc{font-size:0.78rem;color:var(--muted);line-height:1.3}"
        ".tabs-nav{display:flex;background:var(--tab-bg);border:1px solid var(--input-border);border-radius:10px;padding:3px;margin-bottom:1.25rem;gap:3px}"
        ".tab-btn{flex:1;display:flex;align-items:center;justify-content:center;gap:6px;padding:0.55rem 0.75rem;"
        "background:transparent;border:none;border-radius:7px;color:var(--muted);font-size:0.88rem;font-weight:600;cursor:pointer;transition:all .15s ease}"
        ".tab-btn.active{background:var(--tab-active-bg);color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,0.1)}"
        ".field{margin-bottom:1rem}"
        ".field label{display:block;font-size:0.84rem;font-weight:600;margin-bottom:0.35rem}"
        ".field input{width:100%;padding:0.65rem 0.85rem;background:var(--input-bg);border:1px solid var(--input-border);"
        "border-radius:8px;color:var(--text);font-size:0.95rem;transition:border-color .15s ease,box-shadow .15s ease}"
        ".field input:focus{outline:none;border-color:var(--input-focus);box-shadow:0 0 0 3px var(--accent-glow)}"
        ".field-hint{font-size:0.78rem;color:var(--muted);margin-top:0.35rem;line-height:1.35}"
        ".field-hint code{font-family:ui-monospace,SFMono-Regular,monospace;font-size:0.76rem}"
        ".alert{display:flex;align-items:center;gap:10px;padding:0.75rem 1rem;border-radius:8px;font-size:0.88rem;margin-bottom:1.25rem;line-height:1.4}"
        ".alert-error{background:var(--err-bg);border:1px solid var(--err-border);color:var(--err-text)}"
        ".btn-submit{width:100%;padding:0.75rem 1.25rem;background:var(--accent);color:#fff;border:none;border-radius:8px;"
        "font-size:0.95rem;font-weight:600;cursor:pointer;transition:background .15s ease,transform .05s ease;margin-top:0.5rem;box-shadow:0 4px 12px var(--accent-glow)}"
        ".btn-submit:hover{background:var(--accent-hover)}"
        ".btn-submit:active{transform:translateY(1px)}"
        ".actions-sub{text-align:center;margin-top:1rem}"
        ".link-cancel{display:inline-block;color:var(--cancel);text-decoration:none;font-size:0.85rem;transition:color .15s ease}"
        ".link-cancel:hover{color:var(--text);text-decoration:underline}"
        ".auth-footer{text-align:center;margin-top:1.5rem;color:var(--muted);font-size:0.75rem;letter-spacing:0.02em}"
        "</style></head><body>"
        "<div class='auth-wrap'><div class='auth-card'>"
        "<div class='brand-line'>"
        "<svg class='brand-logo' viewBox='0 0 64 64' fill='none' xmlns='http://www.w3.org/2000/svg'>"
        "<defs>"
        "<linearGradient id='cm_g1' x1='8' y1='6' x2='56' y2='58' gradientUnits='userSpaceOnUse'>"
        "<stop stop-color='#818cf8'/><stop offset='1' stop-color='#4f46e5'/>"
        "</linearGradient>"
        "<linearGradient id='cm_g2' x1='18' y1='16' x2='48' y2='48' gradientUnits='userSpaceOnUse'>"
        "<stop stop-color='#FFFFFF'/><stop offset='1' stop-color='#E0E7FF'/>"
        "</linearGradient>"
        "</defs>"
        "<rect x='2' y='2' width='60' height='60' rx='16' fill='url(#cm_g1)'/>"
        "<rect x='6' y='6' width='52' height='52' rx='13' fill='rgba(255,255,255,0.12)'/>"
        "<g stroke='url(#cm_g2)' stroke-width='2.2' stroke-linecap='round' opacity='0.95'>"
        "<path d='M20 28 L32 18 L44 28'/><path d='M20 28 L32 38 L44 28'/><path d='M32 18 L32 38'/><path d='M20 28 L20 44 L32 50 L44 44 L44 28'/>"
        "</g>"
        "<g fill='#FFFFFF'>"
        "<circle cx='32' cy='18' r='3.4'/><circle cx='20' cy='28' r='3.2'/><circle cx='44' cy='28' r='3.2'/><circle cx='32' cy='38' r='3.6'/>"
        "<circle cx='20' cy='44' r='2.8'/><circle cx='44' cy='44' r='2.8'/><circle cx='32' cy='50' r='3.0'/>"
        "</g>"
        "<circle cx='32' cy='38' r='6.5' stroke='rgba(255,255,255,0.6)' stroke-width='1.4' fill='none'/>"
        "</svg>"
        "<div class='brand-text'><span class='brand-title'>Memex</span></div>"
        "</div>"
        "<h1 class='auth-heading'>Sign in to memory</h1>"
        f"<p class='auth-sub'><strong class='client-name'>{html.escape(client_name)}</strong> wants to use your memory.</p>"
        f"<p class='auth-dest'>After you sign in, access goes to <strong>{html.escape(destination)}</strong>.</p>"
        "<div class='scopes-panel'>"
        "<div class='scopes-header'>This app will be able to</div>"
        f"<div class='scopes-list'>{scope_items}</div>"
        "</div>"
        f"{error_box}"
        "<div class='tabs-nav' role='tablist'>"
        f"<button type='button' class='tab-btn{' active' if not is_token_active else ''}' id='tab-btn-password' onclick=\"switchAuthTab('password')\">"
        "<svg width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2'><rect x='3' y='11' width='18' height='11' rx='2' ry='2'></rect><path d='M7 11V7a5 5 0 0 1 10 0v4'></path></svg>"
        "Password</button>"
        f"<button type='button' class='tab-btn{' active' if is_token_active else ''}' id='tab-btn-token' onclick=\"switchAuthTab('token')\">"
        "<svg width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2'><polygon points='13 2 3 14 12 14 11 22 21 10 12 10 13 2'></polygon></svg>"
        "API Token</button>"
        "</div>"
        "<form method='post' action='/oauth/authorize' id='auth-form'>"
        f"{hidden}"
        f"<input type='hidden' name='auth_mode' id='auth_mode' value='{'token' if is_token_active else 'password'}'>"
        f"<div id='section-password' class='auth-section'{password_hidden}>"
        "<div class='field'><label for='username'>Username</label>"
        f"<input id='username' name='username' type='text' autocomplete='username' placeholder='admin'{'' if is_token_active else ' required'}></div>"
        "<div class='field'><label for='password'>Password</label>"
        f"<input id='password' name='password' type='password' autocomplete='current-password' placeholder='••••••••'{'' if is_token_active else ' required'}></div>"
        "</div>"
        f"<div id='section-token' class='auth-section'{token_hidden}>"
        "<div class='field'><label for='token'>API token</label>"
        f"<input id='token' name='token' type='password' autocomplete='off' placeholder='mem_tok_...' spellcheck='false'{' required' if is_token_active else ''}>"
        "<p class='field-hint'>Use a token from <strong>Users → Tokens</strong>. The app gets the same limits as that token.</p></div>"
        "</div>"
        "<button type='submit' class='btn-submit'>Authorize</button>"
        "<div class='actions-sub'>"
        f"<a href='{html.escape(deny_url)}' class='link-cancel'>Deny access</a>"
        "</div></form>"
        "</div></div>"
        "<script>"
        "function switchAuthTab(mode){"
        "var isToken=(mode==='token');"
        "document.getElementById('auth_mode').value=isToken?'token':'password';"
        "document.getElementById('tab-btn-password').classList.toggle('active',!isToken);"
        "document.getElementById('tab-btn-token').classList.toggle('active',isToken);"
        "document.getElementById('section-password').style.display=isToken?'none':'block';"
        "document.getElementById('section-token').style.display=isToken?'block':'none';"
        "var userIn=document.getElementById('username');"
        "var passIn=document.getElementById('password');"
        "var tokIn=document.getElementById('token');"
        "if(isToken){userIn.removeAttribute('required');passIn.removeAttribute('required');tokIn.setAttribute('required','required');tokIn.focus();}"
        "else{tokIn.removeAttribute('required');userIn.setAttribute('required','required');passIn.setAttribute('required','required');userIn.focus();}"
        "}"
        "</script></body></html>"
    )


def _authorize_fields(params: Dict[str, Any], request: Request) -> Optional[Dict[str, Any]]:
    """Validate common authorize/consent parameters. Returns normalized values."""
    client_id = str(params.get("client_id") or "").strip()
    redirect_uri = str(params.get("redirect_uri") or "").strip()
    client = OAuthTokenStore().get_client(client_id)
    if not client or not client.active or not _redirect_registered(
        redirect_uri, client.redirect_uris
    ):
        return None
    if str(params.get("response_type") or "") != "code":
        return None
    challenge = str(params.get("code_challenge") or "").strip()
    method = str(params.get("code_challenge_method") or "S256").strip()
    if not challenge or method != "S256":
        return None
    raw_scope = str(params.get("scope") or " ".join(client.scopes) or "memory:read")
    scopes = [s for s in raw_scope.split() if s in SCOPES and s in client.scopes]
    if not scopes:
        return None
    resource = _canonical(params.get("resource") or _resource(request))
    if resource != _canonical(_resource(request)):
        return None
    return {
        "client": client,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "challenge": challenge,
        "scopes": scopes,
        "resource": resource,
        "state": str(params.get("state") or ""),
    }


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/api/mcp")
async def protected_resource_metadata(request: Request) -> JSONResponse:
    return JSONResponse(_protected_metadata(request), headers={"Cache-Control": "no-store"})


@router.get("/.well-known/oauth-authorization-server")
async def authorization_server_metadata(request: Request) -> JSONResponse:
    return JSONResponse(_server_metadata(request), headers={"Cache-Control": "no-store"})


@router.post("/oauth/register")
async def register_client(request: Request) -> JSONResponse:
    ip = client_ip_from_request(request) or "unknown"
    if not _register_allowed(ip):
        _log.warning("oauth register rate-limited ip=%s", ip)
        return _error(
            "too_many_requests",
            "Client registration rate limit exceeded",
            status=429,
            headers={"Retry-After": str(int(REGISTER_WINDOW_SEC))},
        )
    params = await _params(request)
    uris = _redirect_uris(params.get("redirect_uris"))
    if not uris or any(not _valid_redirect(uri, request) for uri in uris):
        return _error("invalid_redirect_uri", "Use loopback HTTP or an allowed HTTPS origin")
    raw_scopes = params.get("scope") or params.get("scopes") or " ".join(OAUTH_DEFAULT_SCOPES)
    scopes = [s for s in str(raw_scopes).replace(",", " ").split() if s in SCOPES]
    if not scopes:
        return _error("invalid_scope", "No supported memory scopes requested")
    name = str(params.get("client_name") or "MCP client")
    store = OAuthTokenStore()
    client = store.register_client(name, uris, scopes)
    swept = store.sweep_stale_clients()
    if swept:
        _log.info("oauth stale-client sweep removed %d client(s)", swept)
    return JSONResponse(
        status_code=201,
        content={
            "client_id": client.client_id,
            "client_name": client.name,
            "redirect_uris": client.redirect_uris,
            "scope": " ".join(client.scopes),
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/oauth/authorize")
async def authorize(request: Request) -> Any:
    values = _authorize_fields(dict(request.query_params), request)
    if values is None:
        return _invalid_authorize(request)
    fields = {
        "response_type": "code",
        "client_id": values["client_id"],
        "redirect_uri": values["redirect_uri"],
        "scope": " ".join(values["scopes"]),
        "code_challenge": values["challenge"],
        "code_challenge_method": "S256",
        "state": values["state"],
        "resource": values["resource"],
    }
    return _page(_login_html(fields, values["scopes"], values["client"].name))


@router.post("/oauth/authorize")
async def authorize_submit(request: Request) -> Any:
    params = await _params(request)
    values = _authorize_fields(params, request)
    if values is None:
        return _invalid_authorize(request)

    fields = {
        "response_type": "code",
        "client_id": values["client_id"],
        "redirect_uri": values["redirect_uri"],
        "scope": " ".join(values["scopes"]),
        "code_challenge": values["challenge"],
        "code_challenge_method": "S256",
        "state": values["state"],
        "resource": values["resource"],
    }

    auth_mode = str(params.get("auth_mode") or "").strip()
    token = str(params.get("token") or "").strip()
    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "")
    ip = client_ip_from_request(request)
    source_token_id = None
    memory_access = "all"
    allowed_projects: list = []
    allowed_tags: list = []
    allowed_memory_scopes: list = []
    workspace_access = "all"
    allowed_workspaces: list = []
    allowed_tag_slugs: list = []
    scope_acl = False

    if auth.login_rate_limited(ip):
        return _page(
            _login_html(
                fields,
                values["scopes"],
                values["client"].name,
                error="Too many failed attempts. Try again later.",
                active_tab="token" if token or auth_mode == "token" else "password",
            ),
            status=429,
        )

    if token or auth_mode == "token":
        if not token:
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="Enter an API token.",
                    active_tab="token",
                ),
                status=400,
            )
        rec = TokenStore().verify(token, client_ip=ip)
        if not rec:
            auth.record_login_failure(ip)
            audit.record_from_request(
                request,
                action="oauth.authorize",
                actor=("oauth", "token", None),
                outcome="failure",
            )
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="Invalid, expired, or revoked API token.",
                    active_tab="token",
                ),
                status=401,
            )
        scopes = [s for s in values["scopes"] if s in rec.scopes]
        if not scopes:
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="This API token cannot grant the requested scopes.",
                    active_tab="token",
                ),
                status=403,
            )
        auth.clear_login_failures(ip)
        subject = rec.created_by if auth.user_role(rec.created_by) else auth.username()
        auth_method = "token"
        actor_id = rec.id
        source_token_id = rec.id
        memory_access = rec.memory_access
        allowed_projects = list(rec.allowed_projects or [])
        allowed_tags = list(rec.allowed_tags or [])
        allowed_memory_scopes = list(rec.allowed_memory_scopes or [])
        workspace_access = rec.workspace_access
        allowed_workspaces = list(rec.allowed_workspaces or [])
        allowed_tag_slugs = list(rec.allowed_tag_slugs or [])
        scope_acl = bool(rec.scope_acl)
    else:
        if not username and not password:
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="Invalid username or password.",
                    active_tab="password",
                ),
                status=401,
            )
        if not auth.verify(username, password):
            auth.record_login_failure(ip)
            audit.record_from_request(
                request,
                action="oauth.authorize",
                actor=("oauth", username or "unknown", None),
                outcome="failure",
            )
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="Invalid username or password.",
                    active_tab="password",
                ),
                status=401,
            )
        role = auth.user_role(username)
        if not role:
            auth.record_login_failure(ip)
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="Account is disabled.",
                    active_tab="password",
                ),
                status=403,
            )
        access_fields = auth._user_access_fields(username, role)
        if access_fields is None:
            return _page(
                _login_html(fields, values["scopes"], values["client"].name,
                            error="Account is disabled."),
                status=403,
            )
        permitted_scopes = set(ROLE_SCOPES.get(role, [])) | set(access_fields.get("permissions") or [])
        scopes = [s for s in values["scopes"] if s in permitted_scopes]
        if not scopes:
            return _page(
                _login_html(
                    fields,
                    values["scopes"],
                    values["client"].name,
                    error="This account cannot grant the requested scopes.",
                    active_tab="password",
                ),
                status=403,
            )
        auth.clear_login_failures(ip)
        workspace_access = access_fields["workspace_access"]
        allowed_workspaces = list(access_fields["allowed_workspaces"] or [])
        subject = username
        auth_method = "password"
        actor_id = None

    code = CODE_PREFIX + secrets.token_urlsafe(32)
    store = OAuthTokenStore()
    store.save_code(
        code,
        values["client_id"],
        subject,
        scopes,
        values["resource"],
        values["redirect_uri"],
        values["challenge"],
        ttl=_env_int("MEMORY_OAUTH_CODE_TTL", DEFAULT_CODE_TTL),
        source_token_id=source_token_id,
        memory_access=memory_access,
        allowed_projects=allowed_projects,
        allowed_tags=allowed_tags,
        allowed_memory_scopes=allowed_memory_scopes,
        workspace_access=workspace_access,
        allowed_workspaces=allowed_workspaces,
        allowed_tag_slugs=allowed_tag_slugs,
        scope_acl=scope_acl,
    )
    store.save_consent(subject, values["client_id"], scopes)
    audit.record_from_request(
        request,
        action="oauth.authorize",
        actor=("oauth", subject, actor_id),
        details={"client_id": values["client_id"], "scopes": scopes, "auth_method": auth_method},
    )

    target = _authorization_response(
        values["redirect_uri"], _base_url(request), values["state"], code=code
    )
    return RedirectResponse(target, status_code=302)


@router.post("/oauth/token")
async def token(request: Request) -> JSONResponse:
    params = await _params(request)
    grant = str(params.get("grant_type") or "")
    client_id = str(params.get("client_id") or "").strip()
    ip = client_ip_from_request(request) or "unknown"
    lock_remaining = _token_lockout_remaining(ip, client_id)
    if lock_remaining:
        _log.warning("oauth token lockout active client_id=%s ip=%s", client_id, ip)
        return _error(
            "too_many_requests",
            "Too many failed token requests; try again later",
            status=429,
            headers={"Retry-After": str(lock_remaining)},
        )
    client = OAuthTokenStore().get_client(client_id)
    if not client or not client.active:
        return _error("invalid_client", "Unknown or revoked client", 401)
    resource = _canonical(_resource(request))
    supplied = _canonical(params.get("resource") or resource)
    if supplied != resource:
        return _error("invalid_request", "Resource indicator does not match this MCP server")

    if grant == "authorization_code":
        code = str(params.get("code") or "").strip()
        verifier = str(params.get("code_verifier") or "").strip()
        if not code or not verifier:
            return _error("invalid_request", "code and code_verifier are required")
        redeemed = OAuthTokenStore().consume_code(
            code, client_id, str(params.get("redirect_uri") or ""), verifier, resource
        )
        if redeemed is None or redeemed.client_id != client_id:
            return _deny_token(ip, client_id, "bad authorization code")
        result = OAuthTokenStore().issue_tokens(
            redeemed.subject,
            client_id,
            redeemed.scopes,
            resource,
            access_ttl=_env_int("MEMORY_OAUTH_ACCESS_TTL", DEFAULT_ACCESS_TTL),
            refresh_ttl=_env_int("MEMORY_OAUTH_REFRESH_TTL", DEFAULT_REFRESH_TTL),
            source_token_id=redeemed.source_token_id,
            memory_access=redeemed.memory_access,
            allowed_projects=redeemed.allowed_projects,
            allowed_tags=redeemed.allowed_tags,
            allowed_memory_scopes=redeemed.allowed_memory_scopes,
            workspace_access=redeemed.workspace_access,
            allowed_workspaces=redeemed.allowed_workspaces,
            allowed_tag_slugs=redeemed.allowed_tag_slugs,
            scope_acl=redeemed.scope_acl,
        )
        audit.record_from_request(
            request,
            action="oauth.token",
            actor=("oauth", redeemed.subject, None),
            details={"client_id": client_id, "grant": grant},
        )
        _token_success(ip, client_id)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    if grant == "refresh_token":
        refresh = str(params.get("refresh_token") or "").strip()
        result = OAuthTokenStore().rotate_refresh(
            refresh,
            resource,
            client_id,
            access_ttl=_env_int("MEMORY_OAUTH_ACCESS_TTL", DEFAULT_ACCESS_TTL),
            refresh_ttl=_env_int("MEMORY_OAUTH_REFRESH_TTL", DEFAULT_REFRESH_TTL),
        )
        if result is None:
            return _deny_token(ip, client_id, "bad refresh token")
        _token_success(ip, client_id)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return _error("unsupported_grant_type", "Only authorization_code and refresh_token are supported")


@router.post("/oauth/revoke")
async def revoke(request: Request) -> JSONResponse:
    params = await _params(request)
    token = str(params.get("token") or "").strip()
    if token.startswith((ACCESS_PREFIX, REFRESH_PREFIX)):
        OAuthTokenStore().revoke(token)
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


@router.get("/oauth/clients")
async def clients(request: Request) -> JSONResponse:
    identity, _err = auth.resolve_identity(request)
    if not identity or identity.kind != "admin":
        return JSONResponse(
            status_code=403,
            content={"ok": False, "error": "Forbidden: admin session required"},
        )
    store = OAuthTokenStore()
    return JSONResponse({"ok": True, "clients": [c.__dict__ for c in store.list_clients()]})
