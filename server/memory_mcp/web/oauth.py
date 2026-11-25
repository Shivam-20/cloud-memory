"""Built-in OAuth 2.1 authorization server for remote MCP clients.

This module is intentionally self-contained: it reuses the existing user store
for credentials and roles, and issues opaque access/refresh tokens that the
web middleware can verify without a database round-trip to the API token store.
"""

from __future__ import annotations

import html
import json
import os
import secrets
import urllib.parse
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import audit, auth
from .api_tokens import client_ip_from_request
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

SCOPES = ("memory:read", "memory:write", "memory:delete")
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0:0:0:0:0:0:0:1"}


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        return max(1, int(raw)) if raw else default
    except ValueError:
        return default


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
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    if origin == _base_url(request).lower():
        return True
    allowed = {
        item.strip().rstrip("/").lower()
        for item in (os.environ.get("MEMORY_OAUTH_ALLOWED_REDIRECT_ORIGINS") or "").split(",")
        if item.strip()
    }
    return origin in allowed


def _error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"ok": False, "error": error, "error_description": description},
        headers={"Cache-Control": "no-store"},
    )


def _html_error(message: str, status: int = 400) -> HTMLResponse:
    body = (
        "<!doctype html><html><head><meta charset='utf-8'><title>Memory sign-in</title></head>"
        f"<body><h1>Sign-in failed</h1><p>{html.escape(message)}</p></body></html>"
    )
    return HTMLResponse(body, status_code=status)


def _login_html(fields: Dict[str, str], scopes: List[str], client_name: str) -> str:
    hidden = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(str(v))}">'
        for k, v in fields.items()
    )
    scope_items = "".join(f"<li><code>{html.escape(s)}</code></li>" for s in scopes)
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Sign in to memory</title><style>"
        "body{font:16px system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;"
        "color:#1c2330;background:#f7f8fb}form{background:#fff;padding:2rem;border-radius:12px;"
        "box-shadow:0 2px 12px #0001}label{display:block;margin:.8rem 0 .3rem}"
        "input[type=text],input[type=password]{width:100%;box-sizing:border-box;padding:.6rem;"
        "border:1px solid #ccd3df;border-radius:6px}button{margin-top:1.2rem;padding:.7rem 1.2rem;"
        "background:#3448c5;color:#fff;border:0;border-radius:6px;cursor:pointer}"
        "li{margin:.2rem 0}li code{font-size:.9rem}"
        "</style></head><body><form method='post' action='/oauth/authorize'>"
        f"<h1>Sign in to memory</h1><p>{html.escape(client_name)} asks to access your memory.</p>"
        f"<ul>{scope_items}</ul>{hidden}"
        "<label for='username'>Username</label><input id='username' name='username' "
        "autocomplete='username' required>"
        "<label for='password'>Password</label><input id='password' name='password' "
        "type='password' autocomplete='current-password' required>"
        "<button type='submit'>Authorize</button></form></body></html>"
    )


def _authorize_fields(params: Dict[str, Any], request: Request) -> Optional[Dict[str, Any]]:
    """Validate common authorize/consent parameters. Returns normalized values."""
    client_id = str(params.get("client_id") or "").strip()
    redirect_uri = str(params.get("redirect_uri") or "").strip()
    client = OAuthTokenStore().get_client(client_id)
    if not client or not client.active or redirect_uri not in client.redirect_uris:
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
    params = await _params(request)
    uris = _redirect_uris(params.get("redirect_uris"))
    if not uris or any(not _valid_redirect(uri, request) for uri in uris):
        return _error("invalid_redirect_uri", "Use loopback HTTP or an allowed HTTPS origin")
    raw_scopes = params.get("scope") or params.get("scopes") or " ".join(SCOPES)
    scopes = [s for s in str(raw_scopes).replace(",", " ").split() if s in SCOPES]
    if not scopes:
        return _error("invalid_scope", "No supported memory scopes requested")
    name = str(params.get("client_name") or "MCP client")
    client = OAuthTokenStore().register_client(name, uris, scopes)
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
        return _error("invalid_request", "Invalid client, redirect URI, PKCE or scope")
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
    return HTMLResponse(_login_html(fields, values["scopes"], values["client"].name))


@router.post("/oauth/authorize")
async def authorize_submit(request: Request) -> Any:
    params = await _params(request)
    values = _authorize_fields(params, request)
    if values is None:
        return _error("invalid_request", "Invalid client, redirect URI, PKCE or scope")
    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "")
    ip = client_ip_from_request(request)
    if auth.login_rate_limited(ip):
        return _html_error("Too many failed attempts. Try again later.", 429)
    if not auth.verify(username, password):
        auth.record_login_failure(ip)
        audit.record_from_request(
            request,
            action="oauth.authorize",
            actor=("oauth", username or "unknown", None),
            outcome="failure",
        )
        return _html_error("Invalid username or password.", 401)
    role = auth.user_role(username)
    if not role:
        auth.record_login_failure(ip)
        return _html_error("Account is disabled.", 403)
    scopes = [s for s in values["scopes"] if s in ROLE_SCOPES.get(role, [])]
    if not scopes:
        return _html_error("This account cannot grant the requested scopes.", 403)
    auth.clear_login_failures(ip)

    code = CODE_PREFIX + secrets.token_urlsafe(32)
    store = OAuthTokenStore()
    store.save_code(
        code,
        values["client_id"],
        username,
        scopes,
        values["resource"],
        values["redirect_uri"],
        values["challenge"],
        ttl=_env_int("MEMORY_OAUTH_CODE_TTL", DEFAULT_CODE_TTL),
    )
    store.save_consent(username, values["client_id"], scopes)
    audit.record_from_request(
        request,
        action="oauth.authorize",
        actor=("oauth", username, None),
        details={"client_id": values["client_id"], "scopes": scopes},
    )

    parts = urllib.parse.urlsplit(values["redirect_uri"])
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query.append(("code", code))
    if values["state"]:
        query.append(("state", values["state"]))
    target = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
    )
    return RedirectResponse(target, status_code=302)


@router.post("/oauth/token")
async def token(request: Request) -> JSONResponse:
    params = await _params(request)
    grant = str(params.get("grant_type") or "")
    client_id = str(params.get("client_id") or "").strip()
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
            return _error("invalid_grant", "Invalid or expired authorization code")
        result = OAuthTokenStore().issue_tokens(
            redeemed.subject,
            client_id,
            redeemed.scopes,
            resource,
            access_ttl=_env_int("MEMORY_OAUTH_ACCESS_TTL", DEFAULT_ACCESS_TTL),
            refresh_ttl=_env_int("MEMORY_OAUTH_REFRESH_TTL", DEFAULT_REFRESH_TTL),
        )
        audit.record_from_request(
            request,
            action="oauth.token",
            actor=("oauth", redeemed.subject, None),
            details={"client_id": client_id, "grant": grant},
        )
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
            return _error("invalid_grant", "Invalid or expired refresh token")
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
