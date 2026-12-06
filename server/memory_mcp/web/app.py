"""FastAPI app: JSON endpoints backing the memory skill web UI.

Every endpoint wraps the existing Config / MemoryStore / R2Client / diagnose_mongo
logic and returns a uniform ``{"ok": bool, ...}`` envelope so the frontend has
one shape to handle. Errors never raise 500s for expected user-facing failures
(bad config, missing creds, store errors) — they return ``ok: false`` with an
``error`` message instead, matching how the tkinter GUI surfaces the same flows.

The server binds 127.0.0.1 by default for local use. When hosted publicly,
set ``MEMORY_ADMIN_PASSWORD`` (and optionally ``MEMORY_ADMIN_USERNAME``) to
require an admin login; see ``web/auth.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import io
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlsplit
import zipfile
import hashlib
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Pure helpers (no tkinter dependency) — see web/helpers.py for rationale.
from . import auth, oauth
from .. import organization
from .public_url import public_base_url
from .api_guide import build_api_guide, build_skill_prompt
from .api_tokens import AGENT_TOKEN_PRESETS, SCOPE_PRESETS, TokenStore, client_ip_from_request
from .audit import AUDIT_MAX_DAYS, MAX_TITLE, AuditStore, AuditUnavailable, from_request
from .helpers import (
    clamp_limit,
    coerce_ttl,
    completeness_text,
    derive_endpoint,
)
from ..access import (
    AccessDenied,
    MemoryAccessContext,
    allowlists as _policy_allowlists,
    can_access,
    memory_constraint,
    memory_owner,
    memory_write_owner,
    within_limits as _policy_within_limits,
)
from ..config import (
    DEFAULTS,
    Config,
    ConfigError,
    config_dir,
    config_path,
    creds_path,
    mask_secrets,
)
from ..embeddings import diagnose as diagnose_embedding
from ..mongo_db import StoreUnavailable
from ..metrics import (
    inc_dependency_failure,
    observe_backup,
    observe_request,
    prometheus_text,
    snapshot as metrics_snapshot,
)
from ..rate_limit import check as rate_limit_check
from ..r2 import R2Client, R2Error
from ..schema import is_valid_scope, is_valid_type
from ..server import (
    create_server as create_mcp_server,
    reset_request_identity,
    set_request_identity,
)
from ..store import Conflict, MemoryStore, NotFound, StoreError, diagnose_mongo, encode_cursor
# Capture the builtin before any function parameter named `type` shadows it
# (the /api/memories query param is `type`). Handlers use _type(exc) to report
# unexpected exception class names without tripping the shadow.
_type = type

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _audit() -> AuditStore:
    """Audit store factory (patched in tests to use an in-memory Mongo)."""
    return AuditStore()


def _record_audit(request: Request, **kwargs: Any) -> None:
    """Best-effort audit write from a request handler. Never raises."""
    try:
        _audit().record(from_request(request, **kwargs))
    except Exception:  # noqa: BLE001 — audit must never break the request
        log.debug("audit: skipped", exc_info=True)


_DEFAULT_MCP_ALLOWED_HOSTS = (
    "localhost",
    "localhost:*",
    "127.0.0.1",
    "127.0.0.1:*",
    "testserver",
    "testserver:*",
    "llmcontext.duckdns.org",
    "llmcontext.duckdns.org:*",
)


def mcp_allowed_hosts() -> List[str]:
    """Hosts accepted by the MCP transport's DNS-rebinding protection.

    The built-in list keeps local/dev use and the historical DuckDNS address
    working. Operators can add hosts with ``MEMORY_MCP_ALLOWED_HOSTS`` (comma
    separated, e.g. ``memory.example.com,10.0.0.5:8443``). The host of
    ``MEMORY_PUBLIC_BASE_URL`` is added as well, so pointing the public URL at
    a real domain is enough to make remote MCP reachable there. Bare names get
    a ``:*`` variant too, since reverse proxies often change the port.
    """
    hosts = list(_DEFAULT_MCP_ALLOWED_HOSTS)
    seen = set(hosts)

    extra = (os.environ.get("MEMORY_MCP_ALLOWED_HOSTS") or "").split(",")
    base = (os.environ.get("MEMORY_PUBLIC_BASE_URL") or "").strip()
    if base:
        parsed = urlsplit(base if "://" in base else f"https://{base}")
        if parsed.hostname:
            extra.append(parsed.hostname)

    for raw in extra:
        host = raw.strip().lower()
        if not host or host in seen:
            continue
        seen.add(host)
        hosts.append(host)
        if ":" not in host:  # bare host/IPv4 — allow any port as well
            wildcard = f"{host}:*"
            if wildcard not in seen:
                seen.add(wildcard)
                hosts.append(wildcard)
    return hosts


class _McpHttpProxy:
    """ASGI forwarder so each process boot can rebuild Streamable HTTP MCP.

    ``StreamableHTTPSessionManager.run()`` may only be entered once per
    manager instance; tests open multiple ``TestClient`` lifespans, and
    production restarts need a fresh manager too.
    """

    def __init__(self) -> None:
        self.server: Any = None
        self.app: Any = None

    def start(self) -> Any:
        from mcp.server.transport_security import TransportSecuritySettings

        self.server = create_mcp_server()
        self.app = self.server.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=mcp_allowed_hosts(),
            ),
        )
        return self.server

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self.app is None:
            raise RuntimeError("MCP HTTP app not started (lifespan)")
        state = scope.get("state") or {}
        tokens = set_request_identity(state.get("memory_identity"))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_request_identity(tokens)


_mcp_proxy = _McpHttpProxy()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Create the audit TTL/query indexes once per boot (best-effort).
    try:
        _audit().ensure_indexes()
    except Exception:  # noqa: BLE001
        log.debug("audit: index setup skipped at startup", exc_info=True)
    mcp_server = _mcp_proxy.start()
    async with mcp_server.session_manager.run():
        yield


app = FastAPI(
    title="memory HTTP API",
    description=(
        "Global searchable memory for LLMs. "
        "Machine clients use `Authorization: Bearer mem_tok_…` issued in the "
        "admin UI. Public surface: HTTP API (`/api/memories*`) and remote MCP "
        "(`POST /api/mcp/`). Guide: `GET /api/guide`. Skill: `GET /api/skill-prompt`."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)
app.include_router(oauth.router)
# Expose static assets (index.html is served separately at "/" so we control
# the exact root response; CSS/JS live under /static).
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
# Remote MCP (Streamable HTTP). Auth middleware still gates /api/mcp*.
app.mount("/api/mcp", _mcp_proxy)


def _request_base_url(request: Request) -> str:
    """Public base URL for this request (shared with the OAuth authorization server)."""
    return public_base_url(request)


def custom_openapi() -> Dict[str, Any]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version or "1.0.0",
        description=app.description,
        routes=app.routes,
    )
    schema.setdefault("components", {}).setdefault("securitySchemes", {})[
        "BearerAuth"
    ] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "mem_tok_…",
        "description": (
            "API token from admin UI → API Tokens. "
            "Scopes: memory:read, memory:write, memory:delete."
        ),
    }
    # Document bearer on memory routes (informational; enforcement is middleware).
    for path, methods in schema.get("paths", {}).items():
        if path.startswith("/api/memories") or path == "/api/stats":
            for method, op in methods.items():
                if method in ("get", "post", "put", "patch", "delete"):
                    op.setdefault("security", [{"BearerAuth": []}])
    schema["externalDocs"] = {
        "description": "JSON API guide (auth, request/response examples)",
        "url": "/api/guide",
    }
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi  # type: ignore[method-assign]


# ── Auth ───────────────────────────────────────────────────────────────────
# Middleware guards /api/* when MEMORY_ADMIN_PASSWORD is set.
# Accepts admin session cookie OR Bearer API token (scoped). Config / token
# admin routes require cookie only. SPA + static stay public.
# Swagger / OpenAPI are gated by the same auth as /api when auth is on,
# unless MEMORY_PUBLIC_DOCS=1 (useful for an API-first public docs site).
DOCS_PATHS = {"/docs", "/redoc", "/openapi.json"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    started = time.perf_counter()
    if not auth.is_enabled() and not auth.open_mode_allows(
        request.client.host if request.client else ""
    ):
        # Open mode is localhost-only; a raw uvicorn public bind bypasses the
        # run.py bind guard, so non-loopback clients are denied here.
        return JSONResponse(
            status_code=403,
            content=_err(
                "Forbidden: server is in localhost-only mode — "
                "set MEMORY_ADMIN_PASSWORD for remote access"
            ),
        )
    docs_path = (
        path == "/openapi.json"
        or path.startswith("/docs")
        or path.startswith("/redoc")
    )
    if docs_path and auth.is_enabled() and not auth.public_docs_enabled():
        # OpenAPI/Swagger include admin config schemas (Mongo/R2). Keep them
        # admin-cookie only — public clients use /api/guide and /api/mcp/.
        identity, err = auth.resolve_identity(request)
        if err == "forbidden_ip":
            return JSONResponse(
                status_code=403,
                content=_err("Forbidden: client IP not allowed for this token"),
            )
        if not identity or identity.kind != "admin":
            return JSONResponse(
                status_code=403 if identity else 401,
                content=_err(
                    "Forbidden: admin session required"
                    if identity
                    else "Unauthorized"
                ),
            )
        request.state.auth = identity
    if path.startswith("/api") and path not in auth.PUBLIC_API_PATHS:
        identity, err, status = auth.authorize_request(request)
        if err:
            headers = {}
            if status == 401 and (path == "/api/mcp" or path.startswith("/api/mcp/")):
                headers["WWW-Authenticate"] = oauth.oauth_challenge(_request_base_url(request))
            return JSONResponse(status_code=status, content=_err(err), headers=headers)
        # MCP tools/call may need write/delete beyond the path-level read gate.
        if (
            identity is not None
            and request.method.upper() == "POST"
            and (path == "/api/mcp" or path.startswith("/api/mcp/"))
        ):
            body = await request.body()

            async def _replay_receive() -> Dict[str, Any]:
                return {"type": "http.request", "body": body, "more_body": False}

            request = Request(request.scope, _replay_receive)
            needed = auth.mcp_tool_scope(body)
            if needed and not identity.has_scope(needed):
                return JSONResponse(
                    status_code=403,
                    content=_err(f"Forbidden: missing scope {needed}"),
                )
        request.state.auth = identity
        request.scope.setdefault("state", {})["memory_identity"] = identity
    limited = rate_limit_check(request)
    if limited is not None:
        retry, limit = limited
        observe_request(request.method, path, 429)
        return JSONResponse(
            status_code=429,
            content=_err(f"rate limit exceeded ({limit}/min)"),
            headers={"Retry-After": str(retry)},
        )
    response = await call_next(request)
    try:
        observe_request(
            request.method,
            path,
            response.status_code,
            (time.perf_counter() - started) * 1000.0,
        )
    except Exception:  # noqa: BLE001
        pass
    return response

# ── Response envelope helper ──────────────────────────────────────────────
def _ok(**data: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True}
    out.update(data)
    return out


def _err(message: str, **data: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": message}
    out.update(data)
    return out


# ── Request models ────────────────────────────────────────────────────────
# Field names mirror Config attributes (see config.py). All strings optional
# so a partial save round-trips; the backend coerces TTL to int.
class SaveConfigBody(BaseModel):
    mongodb_uri: Optional[str] = None
    mongodb_db: Optional[str] = None
    memory_collection: Optional[str] = None
    r2_account_id: Optional[str] = None
    r2_access_key_id: Optional[str] = None
    r2_secret_access_key: Optional[str] = None
    r2_bucket: Optional[str] = None
    r2_endpoint: Optional[str] = None
    r2_public_base: Optional[str] = None
    r2_presign_ttl: Optional[Any] = None
    embedding_provider: Optional[str] = None
    embedding_model: Optional[str] = None
    embedding_dims: Optional[Any] = None
    cf_account_id: Optional[str] = None
    cf_api_token: Optional[str] = None
    telegram_gateway_url: Optional[str] = None
    telegram_gateway_token: Optional[str] = None
    telegram_allow_chat_ids: Optional[str] = None
    memory_api_base: Optional[str] = None
    memory_api_token: Optional[str] = None
    rate_limit_per_min: Optional[Any] = None
    metrics_token: Optional[str] = None


class TestBody(BaseModel):
    target: str = "all"  # "mongo" | "r2" | "all"


class StoreMemoryBody(BaseModel):
    content: str = ""
    title: Optional[str] = None
    type: Optional[str] = None
    scope: Optional[str] = None
    tags: Optional[List[str]] = None
    agent: Optional[str] = None
    project: Optional[str] = None
    workspace: Optional[str] = None
    memory_id: Optional[str] = None  # explicit id (used by delete-undo)
    metadata: Optional[Dict[str, Any]] = None  # index-only; omit to store {}


class UpdateMemoryBody(BaseModel):
    content: Optional[str] = None
    title: Optional[str] = None
    type: Optional[str] = None
    scope: Optional[str] = None
    tags: Optional[List[str]] = None
    agent: Optional[str] = None
    project: Optional[str] = None
    workspace: Optional[str] = None
    expected_version: Optional[int] = None
    metadata: Optional[Dict[str, Any]] = None  # omit to leave metadata unchanged


class BatchGetBody(BaseModel):
    ids: List[str] = []


class BulkDeleteBody(BaseModel):
    ids: List[str] = []


class BulkEditBody(BaseModel):
    ids: List[str] = []
    add_tags: Optional[List[str]] = None
    remove_tags: Optional[List[str]] = None
    scope: Optional[str] = None
    project: Optional[str] = None
    workspace: Optional[str] = None


class TagRenameBody(BaseModel):
    from_tag: str = ""
    to_tag: str = ""


class TagDeleteBody(BaseModel):
    tag: str = ""


class RestoreBody(BaseModel):
    version: int


class LinkBody(BaseModel):
    related_id: str = ""


class CreateUserBody(BaseModel):
    username: str = ""
    password: str = ""
    role: str = "viewer"
    full_name: str = ""
    email: str = ""
    note: str = ""
    permissions: Optional[List[str]] = None
    workspace_access: Optional[str] = None
    allowed_workspaces: Optional[List[str]] = None


class UpdateUserBody(BaseModel):
    role: Optional[str] = None
    password: Optional[str] = None
    disabled: Optional[bool] = None
    full_name: Optional[str] = None
    email: Optional[str] = None
    note: Optional[str] = None
    permissions: Optional[List[str]] = None
    workspace_access: Optional[str] = None
    allowed_workspaces: Optional[List[str]] = None


class SignupBody(BaseModel):
    username: str = ""
    password: str = ""
    full_name: str = ""
    email: str = ""
    note: str = ""


class ApproveSignupBody(BaseModel):
    role: str = "viewer"
    permissions: Optional[List[str]] = None
    workspace_access: Optional[str] = None
    allowed_workspaces: Optional[List[str]] = None


class FromWranglerBody(BaseModel):
    save_token: bool = False
    fill_r2: bool = False


class LoginBody(BaseModel):
    username: str = ""
    password: str = ""


class CreateTokenBody(BaseModel):
    name: str = ""
    scopes: Optional[List[str]] = None
    preset: Optional[str] = None  # read | write | read_write | full_memory | admin
    expires_in_days: Optional[int] = None
    expires_at: Optional[int] = None
    allowed_ips: Optional[List[str]] = None
    memory_access: Optional[str] = None  # "own" (default) | "all"
    workspace_access: Optional[str] = None  # "all" | "selected" (new tokens default selected)
    allowed_workspaces: Optional[List[str]] = None  # selected + [] means no workspaces
    allowed_projects: Optional[List[str]] = None  # legacy alias; empty alone means all
    allowed_tags: Optional[List[str]] = None  # empty/omit = any tag
    allowed_memory_scopes: Optional[List[str]] = None  # empty/omit = any memory scope
    scope_acl: Optional[bool] = None  # enforce memory scope as access boundary
    for_user: Optional[str] = None  # account this token is issued for (optional)


class UpdateTokenBody(BaseModel):
    name: Optional[str] = None
    scopes: Optional[List[str]] = None
    expires_at: Optional[int] = None
    clear_expiry: bool = False
    allowed_ips: Optional[List[str]] = None
    unrevoke: bool = False
    memory_access: Optional[str] = None
    workspace_access: Optional[str] = None
    allowed_workspaces: Optional[List[str]] = None
    allowed_projects: Optional[List[str]] = None  # legacy alias; [] alone restores all
    allowed_tags: Optional[List[str]] = None
    allowed_memory_scopes: Optional[List[str]] = None
    scope_acl: Optional[bool] = None

# ── Field metadata shared with the frontend ───────────────────────────────
# (label, attr, secret?, help text, section). Kept in sync with setup_gui.FIELDS
# but defined here so the web UI is self-contained and tested independently.
FIELDS = [
    ("MongoDB URI *", "mongodb_uri", True, "Atlas connection string (Connect → Drivers)", "MongoDB"),
    ("MongoDB database", "mongodb_db", False, "e.g. llm_memory", "MongoDB"),
    ("Collection name", "memory_collection", False, "e.g. memories", "MongoDB"),
    ("R2 account ID *", "r2_account_id", False, "Cloudflare dashboard → R2", "Cloudflare R2"),
    ("R2 access key ID *", "r2_access_key_id", True, "from an R2 API token", "Cloudflare R2"),
    ("R2 secret access key *", "r2_secret_access_key", True, "from an R2 API token", "Cloudflare R2"),
    ("R2 bucket", "r2_bucket", False, "e.g. llm-memory", "Cloudflare R2"),
    ("R2 endpoint", "r2_endpoint", False, "blank = auto: https://<acct>.r2.cloudflarestorage.com", "Cloudflare R2"),
    ("R2 public base URL", "r2_public_base", False, "blank = private bucket", "Cloudflare R2"),
    ("Presigned URL TTL (sec)", "r2_presign_ttl", False, "default 3600", "Cloudflare R2"),
    (
        "Embedding provider",
        "embedding_provider",
        False,
        "none (off) | cloudflare (Workers AI)",
        "Semantic search",
    ),
    (
        "Embedding model",
        "embedding_model",
        False,
        "@cf/baai/bge-base-en-v1.5 (768-dim)",
        "Semantic search",
    ),
    (
        "Embedding dims",
        "embedding_dims",
        False,
        "must match the model; 768 for bge-base",
        "Semantic search",
    ),
    (
        "Workers AI account ID",
        "cf_account_id",
        False,
        "blank = R2 account; set if Workers AI is on a different Cloudflare account",
        "Semantic search",
    ),
    (
        "Cloudflare API token",
        "cf_api_token",
        True,
        "Workers AI:Read API token. Leave blank to use `wrangler login` (do not paste an R2 dashboard token or CF_API_TOKEN)",
        "Semantic search",
    ),
    (
        "Gateway URL",
        "telegram_gateway_url",
        False,
        "telegram-gateway base, e.g. https://tg.dev4help.in",
        "Telegram capture",
    ),
    (
        "Gateway API token",
        "telegram_gateway_token",
        True,
        "tgw_… from telegram-gateway admin (per-service credential)",
        "Telegram capture",
    ),
    (
        "Allowed chat IDs",
        "telegram_allow_chat_ids",
        False,
        "comma-separated Telegram chat ids that may store (yours)",
        "Telegram capture",
    ),
    (
        "Memory API base URL",
        "memory_api_base",
        False,
        "this host, e.g. https://llmcontext.duckdns.org",
        "Telegram capture",
    ),
    (
        "Memory API token",
        "memory_api_token",
        True,
        "mem_tok_… from Tokens tab (memory:read + memory:write)",
        "Telegram capture",
    ),
    (
        "Rate limit (req/min)",
        "rate_limit_per_min",
        False,
        "0 = off; per token or IP, /api/health exempt",
        "API limits",
    ),
    (
        "Metrics scrape token",
        "metrics_token",
        True,
        "optional Bearer for GET /metrics when admin password is set",
        "API limits",
    ),
]

TYPES = ["note", "fact", "decision", "task", "preference", "reference", "code", "conversation"]
SCOPES = ["global", "project", "agent", "user"]


def _metrics_allowed(request: Request) -> bool:
    if not auth.is_enabled():
        return True
    token = (os.environ.get("MEMORY_METRICS_TOKEN") or "").strip()
    if not token:
        try:
            token = (Config.load(allow_partial=True).metrics_token or "").strip()
        except Exception:  # noqa: BLE001
            token = ""
    if token:
        got = request.headers.get("authorization") or ""
        if got.lower().startswith("bearer ") and got.split(None, 1)[1].strip() == token:
            return True
    identity, err, _status = auth.authorize_request(request)
    if err:
        return False
    if identity is None:
        return False
    if getattr(identity, "kind", "") == "admin":
        return True
    scopes = getattr(identity, "scopes", ()) or ()
    return "admin" in scopes


# ── Health ────────────────────────────────────────────────────────────────
@app.get("/api/health", tags=["meta"])
def health() -> Dict[str, Any]:
    """Lightweight liveness probe used by the launcher's wait-for-ready loop."""
    return _ok(status="ok")


def _dependency_checks() -> Dict[str, Dict[str, Any]]:
    """Sanitized Mongo/R2 reachability: stable codes only, never config text."""
    checks: Dict[str, Dict[str, Any]] = {
        "mongo": {"ok": False},
        "r2": {"ok": False},
    }
    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError:
        log.warning("ready: configuration unavailable")
        return checks
    if cfg.is_mongo_configured():
        try:
            checks["mongo"] = {"ok": diagnose_mongo(cfg).ok}
        except Exception:  # noqa: BLE001 — readiness must not raise
            log.warning("ready: mongo check failed", exc_info=True)
    if cfg.is_r2_configured():
        try:
            checks["r2"] = {"ok": R2Client(cfg).diagnose().ok}
        except Exception:  # noqa: BLE001 — readiness must not raise
            log.warning("ready: r2 check failed", exc_info=True)
    for name, check in checks.items():
        check["code"] = f"{name}_ok" if check["ok"] else f"{name}_unavailable"
        if not check["ok"]:
            inc_dependency_failure(name)
    return checks


@app.get("/api/ready", tags=["meta"])
def ready() -> JSONResponse:
    """Dependency readiness: 200 only when Mongo and R2 are usable, else 503."""
    checks = _dependency_checks()
    ok = all(check["ok"] for check in checks.values())
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"ok": ok, "checks": checks},
    )


@app.get("/metrics", tags=["meta"], include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    if not _metrics_allowed(request):
        return JSONResponse(status_code=401, content=_err("metrics auth required"))
    return Response(
        content=prometheus_text(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/api/metrics", tags=["meta"])
def api_metrics() -> Dict[str, Any]:
    return _ok(**metrics_snapshot())


# ── Public API docs for LLMs / integrators ────────────────────────────────
@app.get("/api/guide", tags=["meta"])
def api_guide(request: Request) -> Dict[str, Any]:
    """Open API guide: auth, scopes, endpoints, request/response examples.

    Documents the hosted HTTP API and remote HTTP MCP only.
    """
    base = _request_base_url(request)
    return _ok(guide=build_api_guide(base))


@app.get("/api/skill-prompt", tags=["meta"])
def skill_prompt(
    request: Request,
    format: str = "json",
    token_env: str = "MEMORY_API_TOKEN",
) -> Any:
    """Paste-ready prompt that teaches an LLM to use this host as memory.

    Query:
      - ``format=json`` (default) → ``{ok, prompt, base_url, ...}``
      - ``format=text`` or ``markdown`` → raw markdown body
      - ``token_env`` → env var name referenced in the prompt
    """
    base = _request_base_url(request)
    prompt = build_skill_prompt(base, token_env=token_env or "MEMORY_API_TOKEN")
    fmt = (format or "json").strip().lower()
    if fmt in ("text", "md", "markdown", "plain"):
        return PlainTextResponse(prompt, media_type="text/markdown; charset=utf-8")
    return _ok(
        prompt=prompt,
        base_url=base,
        token_env=token_env or "MEMORY_API_TOKEN",
        mcp_url=f"{base}/api/mcp/",
        guide_url=f"{base}/api/guide",
    )


# ── Auth ──────────────────────────────────────────────────────────────────
@app.post("/api/login")
def login(body: LoginBody, request: Request, response: Response) -> Any:
    """Verify admin credentials and set the session cookie.

    Bad credentials return **401**; repeated failures from the same IP return
    **429** once the per-IP threshold is exceeded. Successful login returns
    200 with the session cookie set.
    """
    if not auth.is_enabled():
        return _ok(message="Auth is not enabled.")
    ip = client_ip_from_request(request) or "unknown"
    if auth.login_rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content=_err("Too many login attempts. Try again later."),
        )
    if not auth.verify(body.username, body.password):
        auth.record_login_failure(ip)
        _record_audit(
            request,
            action="auth.login_failed",
            outcome="failure",
            actor=("admin", (body.username or "").strip() or "?", None),
            details={"username": (body.username or "").strip()},
        )
        return JSONResponse(
            status_code=401,
            content=_err("Invalid username or password."),
        )
    auth.clear_login_failures(ip)
    session_user = (body.username or "").strip() or auth.username()
    if session_user != auth.username():
        try:
            from .users import UserStore

            UserStore().touch_login(session_user)
        except Exception:  # noqa: BLE001 — stamping must never block a login
            pass
    _record_audit(
        request,
        action="auth.login",
        actor=("admin", auth.username(), None),
        details={"username": auth.username()},
    )
    token = auth.create_token(session_user)
    xf_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    is_https = request.url.scheme == "https" or (
        auth.trust_proxy() and xf_proto == "https"
    ) or (os.environ.get("MEMORY_PUBLIC_BASE_URL") or "").startswith("https://")
    response.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=auth.SESSION_TTL,
        httponly=True,
        samesite="lax",
        secure=is_https,
    )
    return _ok(username=session_user, role=auth.user_role(session_user))


@app.post("/api/logout")
def logout(request: Request, response: Response) -> Dict[str, Any]:
    """Clear the session cookie."""
    if auth.is_enabled():
        _record_audit(request, action="auth.logout")
    response.delete_cookie(auth.COOKIE_NAME)
    return _ok()


@app.get("/api/me")
def me(request: Request) -> Dict[str, Any]:
    """Return the caller's effective auth and organization capabilities."""
    identity, error = auth.resolve_identity(request)
    authenticated = identity is not None and error is None
    if not authenticated:
        return _ok(
            auth_enabled=auth.is_enabled(), authenticated=False, username=None,
            role=None, kind=None, scopes=[], permissions=[], workspace_access=None,
            allowed_workspaces=[], memory_access=None,
            capabilities={
                "memory:read": False, "memory:write": False,
                "memory:delete": False, "workspace:manage": False,
                "tag:manage": False,
            },
        )

    kind = identity.kind
    if not auth.is_enabled():
        role = None
    elif kind == "admin":
        role = "admin"
    elif kind == "user":
        role = auth.user_role(identity.name)
    elif kind == "oauth" and (
        identity.token_id is None
        or (identity.owner_key and identity.owner_key.startswith("oauth:"))
    ):
        role = auth.user_role(identity.name)
    else:
        role = None

    capability_names = (
        "memory:read", "memory:write", "memory:delete", "workspace:manage",
        "tag:manage", "admin",
    )
    capabilities = {name: bool(identity.has_scope(name)) for name in capability_names}
    permissions = [
        name for name in ("workspace:manage", "tag:manage")
        if capabilities[name]
    ]
    workspace_access = identity.workspace_access or "all"
    allowed_workspaces = (
        list(identity.allowed_workspaces or []) if workspace_access == "selected" else []
    )
    return _ok(
        auth_enabled=auth.is_enabled(), authenticated=True,
        username=identity.name if auth.is_enabled() else None,
        role=role, kind=kind,
        scopes=[name for name, allowed in capabilities.items() if allowed],
        permissions=permissions, workspace_access=workspace_access,
        allowed_workspaces=allowed_workspaces,
        memory_access=identity.memory_access, capabilities=capabilities,
    )


# ── Schema ────────────────────────────────────────────────────────────────
@app.get("/api/schema")
def schema() -> Dict[str, Any]:
    """Static form definition so the frontend renders fields dynamically."""
    return _ok(
        fields=[
            {"label": label, "attr": attr, "secret": secret, "help": help_text, "section": section}
            for label, attr, secret, help_text, section in FIELDS
        ],
        types=TYPES,
        scopes=SCOPES,
        defaults=DEFAULTS,
    )


# ── Config ────────────────────────────────────────────────────────────────
@app.get("/api/config")
def get_config() -> Dict[str, Any]:
    """Resolved config (secrets masked) + a one-line backend-status summary."""
    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError as exc:
        return _err(f"Could not read config: {exc}")
    data = mask_secrets(cfg.as_dict())
    # Also surface the resolved endpoint (derived from account id if blank).
    data["r2_resolved_endpoint"] = cfg.r2_resolved_endpoint or "(derived from account id)"
    return _ok(
        config=data,
        complete=cfg.is_complete(),
        missing=cfg.missing(),
        status_line=completeness_text(cfg),
        mongo_configured=cfg.is_mongo_configured(),
        r2_configured=cfg.is_r2_configured(),
    )


@app.get("/api/config/raw")
def get_raw_config(request: Request) -> Dict[str, Any]:
    """Unmasked current values for populating the edit form.

    Served on a separate endpoint from the masked view so the form can
    prefill real secrets while the read-only Config tab stays masked.
    """
    _record_audit(request, action="config.raw_read", details={"endpoint": "/api/config/raw"})
    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError as exc:
        return _err(f"Could not read config: {exc}")
    raw: Dict[str, Any] = {}
    for _, attr, _, _, _ in FIELDS:
        val = getattr(cfg, attr, "")
        if attr == "r2_presign_ttl" and not val:
            val = DEFAULTS["r2_presign_ttl"]
        raw[attr] = val if val is not None else ""
    return _ok(values=raw)


@app.post("/api/config")
def save_config(body: SaveConfigBody) -> Dict[str, Any]:
    """Save the submitted fields (creds → creds.db, settings → config.toml).

    Partial saves are allowed so Mongo can be filled and tested before R2
    (and vice versa). ``complete`` / ``missing`` in the response reflect
    overall readiness; they do not block the write.
    """
    try:
        current = Config.load(allow_partial=True)
    except ConfigError as exc:
        return _err(f"Could not read existing config: {exc}")

    # Apply only the fields the frontend sent; preserve the rest.
    updates: Dict[str, Any] = {}
    for _, attr, _, _, _ in FIELDS:
        raw = getattr(body, attr, None)
        if raw is None:
            continue
        raw = str(raw).strip()
        # Common paste mistake: space after "user: " in mongodb+srv URIs.
        if attr == "mongodb_uri" and raw:
            raw = raw.replace(" ", "")
        if attr == "r2_presign_ttl":
            updates[attr] = coerce_ttl(raw)
        elif attr == "embedding_dims":
            try:
                updates[attr] = int(raw) if raw else DEFAULTS["embedding_dims"]
            except ValueError:
                updates[attr] = DEFAULTS["embedding_dims"]
        elif attr == "rate_limit_per_min":
            try:
                updates[attr] = max(0, int(raw)) if raw else 0
            except ValueError:
                updates[attr] = 0
        else:
            updates[attr] = raw

    # Build the new Config via dataclass replacement.
    from dataclasses import replace

    new_cfg = replace(current, **updates)

    try:
        path = new_cfg.save()
    except Exception as exc:  # noqa: BLE001 — surface any save failure cleanly
        return _err(f"Save failed: {exc}")
    return _ok(
        path=str(path),
        complete=new_cfg.is_complete(),
        missing=new_cfg.missing(),
    )

@app.get("/api/config/path")
def config_path_info() -> Dict[str, Any]:
    """Config file + credential-store paths and whether they exist."""
    path = config_path()
    cpath = creds_path()
    folder = config_dir()
    return _ok(
        path=str(path),
        creds_path=str(cpath),
        folder=str(folder),
        exists=path.exists(),
        creds_exists=cpath.exists(),
    )


@app.get("/api/config/wrangler")
def config_wrangler_status() -> Dict[str, Any]:
    """Discover Cloudflare login via Wrangler (no secrets). Admin cookie only."""
    from ..wrangler_creds import discover

    disc = discover()
    payload = disc.public_dict()
    if disc.error and not disc.logged_in:
        return _err(disc.error, **payload)
    return _ok(**payload)


@app.post("/api/config/from-wrangler")
def config_from_wrangler(request: Request, body: FromWranglerBody) -> Dict[str, Any]:
    """Set Workers AI account from Wrangler. Does not overwrite Mongo or R2 S3 keys."""
    from ..wrangler_creds import apply_to_config, discover

    try:
        current = Config.load(allow_partial=True)
    except ConfigError as exc:
        return _err(f"Could not read existing config: {exc}")
    disc = discover()
    if not disc.ok:
        return _err(disc.error or "wrangler discovery failed", **disc.public_dict())
    new_cfg = apply_to_config(
        current, disc, save_token=body.save_token, fill_r2=body.fill_r2
    )
    try:
        path = new_cfg.save(credentials=body.save_token)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Save failed: {exc}")
    _record_audit(
        request,
        action="config.from_wrangler",
        details={
            "save_token": body.save_token,
            "fill_r2": body.fill_r2,
            "cf_account_id": new_cfg.cf_account_id,
        },
    )
    return _ok(
        path=str(path),
        cf_account_id=new_cfg.cf_account_id,
        embedding_provider=new_cfg.embedding_provider,
        wrangler=disc.public_dict(),
        complete=new_cfg.is_complete(),
        missing=new_cfg.missing(),
    )


# ── API tokens (admin cookie only) ────────────────────────────────────────
@app.get("/api/tokens")
def list_tokens(
    for_user: Optional[str] = Query(
        None,
        description='Filter by account: username, or "__unassigned__" for legacy tokens',
    ),
) -> Dict[str, Any]:
    """List API tokens (metadata only — no secrets)."""
    rows = [t.to_public_dict() for t in TokenStore().list(for_user=for_user)]
    return _ok(
        tokens=rows,
        presets=SCOPE_PRESETS,
        agent_presets=AGENT_TOKEN_PRESETS,
        usage=TokenStore().usage_totals(),
        usage_days=30,
    )


@app.get("/api/tokens/usage", tags=["tokens"], summary="Token request usage")
def tokens_usage(
    days: int = Query(30, ge=1, le=365, description="Window in days (1–365)"),
) -> Dict[str, Any]:
    """Per-token request counts over the last N days (+ per-token daily series)."""
    store = TokenStore()
    totals = store.usage_totals(days=days)
    series = {tid: store.usage_series(tid, days=days) for tid in totals}
    return _ok(totals=totals, series=series, days=days)



@app.get("/api/tokens/expiring", tags=["tokens"], summary="Tokens expiring soon")
def tokens_expiring(
    days: int = Query(7, ge=1, le=365, description="Window in days (1–365)"),
) -> Dict[str, Any]:
    """Active tokens expiring within N days — for renewal reminders/banner."""
    rows = [t.to_public_dict() for t in TokenStore().expiring(days=days)]
    return _ok(tokens=rows, days=days)


@app.post("/api/tokens")
def create_token(body: CreateTokenBody, request: Request) -> Dict[str, Any]:
    """Create a token. Plaintext secret is returned once."""
    scopes = body.scopes
    if body.preset:
        preset = SCOPE_PRESETS.get((body.preset or "").strip())
        if not preset:
            return _err(
                f"Unknown preset: {body.preset}. "
                f"Choose one of: {', '.join(SCOPE_PRESETS)}"
            )
        scopes = preset
    if not scopes:
        return _err("scopes or preset is required")
    created_by = "admin"
    identity = getattr(request.state, "auth", None)
    if identity and getattr(identity, "name", None):
        created_by = identity.name
    try:
        rec, plaintext = TokenStore().create(
            name=body.name,
            scopes=scopes,
            expires_in_days=body.expires_in_days,
            expires_at=body.expires_at,
            allowed_ips=body.allowed_ips,
            created_by=created_by,
            memory_access=body.memory_access or "own",
            allowed_projects=body.allowed_projects,
            workspace_access=body.workspace_access,
            allowed_workspaces=body.allowed_workspaces,
            allowed_tags=body.allowed_tags,
            allowed_memory_scopes=body.allowed_memory_scopes,
            scope_acl=bool(body.scope_acl),
            for_user=(body.for_user or "").strip(),
        )
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"Could not create token: {exc}")
    data = rec.to_public_dict()
    data["token"] = plaintext
    _record_audit(
        request,
        action="token.create",
        resource_type="token",
        resource_id=rec.id,
        details={
            "name": rec.name,
            "scopes": list(rec.scopes),
            "memory_access": rec.memory_access,
            "scope_acl": bool(rec.scope_acl),
            "workspace_access": rec.workspace_access,
            "allowed_workspaces": rec.allowed_workspaces,
            "for_user": rec.for_user,
        },
    )
    return _ok(
        token=data,
        warning="Copy the token now — it will not be shown again.",
    )


@app.patch("/api/tokens/{token_id}")
def update_token(token_id: str, body: UpdateTokenBody, request: Request) -> Dict[str, Any]:
    """Update token metadata (name, scopes, expiry, IPs). Does not rotate secret."""
    try:
        rec = TokenStore().update(
            token_id,
            name=body.name,
            scopes=body.scopes,
            expires_at=body.expires_at,
            clear_expiry=body.clear_expiry,
            allowed_ips=body.allowed_ips,
            unrevoke=body.unrevoke,
            memory_access=body.memory_access,
            allowed_projects=body.allowed_projects,
            workspace_access=body.workspace_access,
            allowed_workspaces=body.allowed_workspaces,
            allowed_tags=body.allowed_tags,
            allowed_memory_scopes=body.allowed_memory_scopes,
            scope_acl=body.scope_acl,
        )
    except ValueError as exc:
        return _err(str(exc))
    if not rec:
        return _err("Token not found")
    _record_audit(
        request,
        action="token.update",
        resource_type="token",
        resource_id=token_id,
        details={
            "name": rec.name,
            "memory_access": rec.memory_access,
            "scope_acl": bool(rec.scope_acl),
            "workspace_access": rec.workspace_access,
            "allowed_workspaces": rec.allowed_workspaces,
        },
    )
    return _ok(token=rec.to_public_dict())


@app.post("/api/tokens/{token_id}/revoke")
def revoke_token(token_id: str, request: Request) -> Dict[str, Any]:
    rec = TokenStore().revoke(token_id)
    if not rec:
        return _err("Token not found")
    _record_audit(
        request,
        action="token.revoke",
        resource_type="token",
        resource_id=token_id,
        details={"name": rec.name},
    )
    return _ok(token=rec.to_public_dict())


@app.post("/api/tokens/{token_id}/pause")
def pause_token(token_id: str, request: Request) -> Dict[str, Any]:
    """Pause a token (same as revoke — requests are rejected until resumed)."""
    rec = TokenStore().revoke(token_id)
    if not rec:
        return _err("Token not found")
    _record_audit(
        request,
        action="token.pause",
        resource_type="token",
        resource_id=token_id,
        details={"name": rec.name},
    )
    return _ok(token=rec.to_public_dict())


@app.post("/api/tokens/{token_id}/resume")
def resume_token(token_id: str, request: Request) -> Dict[str, Any]:
    """Resume a paused token."""
    try:
        rec = TokenStore().update(token_id, unrevoke=True)
    except ValueError as exc:
        return _err(str(exc))
    if not rec:
        return _err("Token not found")
    _record_audit(
        request,
        action="token.resume",
        resource_type="token",
        resource_id=token_id,
        details={"name": rec.name},
    )
    return _ok(token=rec.to_public_dict())


@app.post("/api/tokens/{token_id}/rotate")
def rotate_token(token_id: str, request: Request) -> Dict[str, Any]:
    """Rotate a token secret. Plaintext is returned once; old bearer strings stop working."""
    rotated = TokenStore().rotate(token_id)
    if not rotated:
        return _err("Token not found")
    rec, plaintext = rotated
    data = rec.to_public_dict()
    data["token"] = plaintext
    _record_audit(
        request,
        action="token.rotate",
        resource_type="token",
        resource_id=token_id,
        details={"name": rec.name},
    )
    return _ok(
        token=data,
        warning="Copy the new token now — it will not be shown again.",
    )


@app.delete("/api/tokens/{token_id}")
def delete_token(token_id: str, request: Request) -> Dict[str, Any]:
    rec = TokenStore().get(token_id)
    if not TokenStore().delete(token_id):
        return _err("Token not found")
    _record_audit(
        request,
        action="token.delete",
        resource_type="token",
        resource_id=token_id,
        details={"name": rec.name if rec else None},
    )
    return _ok(deleted=True, id=token_id)


# ── Users (admin cookie only) ─────────────────────────────────────────────
@app.get("/api/users", tags=["users"], summary="List user accounts")
def list_users() -> Dict[str, Any]:
    """List user accounts (metadata only) + the available roles."""
    from .users import ROLES, UserStore

    return _ok(users=[u.to_public_dict() for u in UserStore().list()], roles=list(ROLES))


@app.post("/api/users", tags=["users"], summary="Create a user account")
def create_user(body: CreateUserBody, request: Request) -> Dict[str, Any]:
    """Create a user with a role (viewer/editor/admin)."""
    from .users import UserStore

    if (body.username or "").strip() == auth.username():
        return _err("cannot create a user with the environment admin's name")
    try:
        u = UserStore().create(
            username=body.username, password=body.password, role=body.role,
            full_name=body.full_name.strip(), email=body.email.strip(),
            note=body.note.strip(), permissions=body.permissions,
            workspace_access=body.workspace_access,
            allowed_workspaces=body.allowed_workspaces,
        )
    except ValueError as exc:
        return _err(str(exc))
    _record_audit(
        request,
        action="user.create",
        resource_type="user",
        resource_id=u.username,
        details={
            "role": u.role, "permissions": u.permissions,
            "workspace_access": u.workspace_access,
            "allowed_workspaces": u.allowed_workspaces,
        },
    )
    return _ok(user=u.to_public_dict())


@app.patch("/api/users/{username}", tags=["users"], summary="Update a user account")
def update_user(username: str, body: UpdateUserBody, request: Request) -> Dict[str, Any]:
    """Update a user's role, password, or enabled state."""
    from .users import UserStore

    try:
        u = UserStore().update(
            username, role=body.role, password=body.password, disabled=body.disabled,
            full_name=body.full_name, email=body.email, note=body.note,
            permissions=body.permissions, workspace_access=body.workspace_access,
            allowed_workspaces=body.allowed_workspaces,
        )
    except ValueError as exc:
        return _err(str(exc))
    if not u:
        return _err("User not found")
    _record_audit(
        request,
        action="user.update",
        resource_type="user",
        resource_id=username,
        details={
            "role": u.role, "disabled": u.disabled,
            "permissions": u.permissions, "workspace_access": u.workspace_access,
            "allowed_workspaces": u.allowed_workspaces,
        },
    )
    return _ok(user=u.to_public_dict())


@app.delete("/api/users/{username}", tags=["users"], summary="Delete a user account")
def delete_user(username: str, request: Request) -> Dict[str, Any]:
    """Delete a user account (the environment admin is never stored here)."""
    from .users import UserStore

    if not UserStore().delete(username):
        return _err("User not found")
    _record_audit(request, action="user.delete", resource_type="user", resource_id=username)
    return _ok(deleted=True, username=username)


# ── Signup (public request → admin approval) ─────────────────────────────
@app.post("/api/signup", tags=["users"], summary="Request an account")
def request_signup(body: SignupBody, request: Request) -> Any:
    """Public: file an access request for an admin to approve."""
    from .users import SignupStore

    ip = client_ip_from_request(request) or "unknown"
    if auth.signup_rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content=_err("Too many signup requests. Try again later."),
        )
    username = (body.username or "").strip().lower()
    if not username or not (body.password or ""):
        return _err("Username and password are required.")
    if len(body.password) < 8:
        return _err("Password must be at least 8 characters.")
    try:
        rec = SignupStore().request(
            username=username, password=body.password,
            full_name=body.full_name.strip(), email=body.email.strip(),
            note=body.note.strip(),
        )
    except ValueError as exc:
        auth.record_signup_attempt(ip)
        return JSONResponse(status_code=409, content=_err(str(exc)))
    auth.record_signup_attempt(ip)
    _record_audit(
        request,
        action="signup.request",
        resource_type="signup_request",
        resource_id=rec.id,
        details={"username": rec.username, "email": rec.email},
    )
    return _ok(
        message="Request sent. An admin will review it — you can sign in once approved.",
        request=rec.to_public_dict(),
    )


@app.get("/api/signup-requests", tags=["users"], summary="List pending signup requests")
def list_signup_requests() -> Dict[str, Any]:
    from .users import SignupStore

    reqs = SignupStore().list_pending()
    return _ok(requests=[r.to_public_dict() for r in reqs])


@app.post(
    "/api/signup-requests/{rid}/approve",
    tags=["users"],
    summary="Approve a signup request",
)
def approve_signup(rid: str, body: ApproveSignupBody, request: Request) -> Any:
    from .users import SignupStore, UserStore

    try:
        user = SignupStore().approve(
            rid, body.role, permissions=body.permissions,
            workspace_access=body.workspace_access,
            allowed_workspaces=body.allowed_workspaces,
        )
    except ValueError as exc:
        return _err(str(exc))
    if not user:
        return _err("Request not found (or already handled).")
    _record_audit(
        request,
        action="signup.approve",
        resource_type="user",
        resource_id=user.username,
        details={
            "request_id": rid, "role": user.role,
            "permissions": user.permissions,
            "workspace_access": user.workspace_access,
            "allowed_workspaces": user.allowed_workspaces,
        },
    )
    return _ok(user=user.to_public_dict())


@app.post(
    "/api/signup-requests/{rid}/deny",
    tags=["users"],
    summary="Deny a signup request",
)
def deny_signup(rid: str, request: Request) -> Any:
    from .users import SignupStore

    if not SignupStore().deny(rid):
        return _err("Request not found (or already handled).")
    _record_audit(
        request,
        action="signup.deny",
        resource_type="signup_request",
        resource_id=rid,
    )
    return _ok(denied=True, id=rid)


# ── Audit log (admin cookie only) ─────────────────────────────────────────
def _audit_since(days: int) -> datetime:
    """Lower bound for the retention window (clamped to 30 days)."""
    days = max(1, min(int(days or AUDIT_MAX_DAYS), AUDIT_MAX_DAYS))
    return datetime.now(timezone.utc) - timedelta(days=days)


@app.get(
    "/api/audit",
    tags=["audit"],
    summary="Audit events (last 30 days)",
    response_description="Paginated audit events",
)
def audit_log(
    user: str = Query("", description="Filter by actor name (exact)"),
    action: str = Query("", description="Filter by action, e.g. memory.store"),
    days: int = Query(30, description="Window in days (max 30)"),
    limit: int = Query(50, description="Page size 1–200"),
    page: int = Query(1, description="1-based page"),
) -> Dict[str, Any]:
    """Admin-only audit feed — Bearer API tokens never see this.

    Records logins, logouts, and memory/token mutations for the last 30 days,
    grouped by the actor (admin session name or API token name).
    """
    act_days = max(1, min(int(days or AUDIT_MAX_DAYS), AUDIT_MAX_DAYS))
    page_n = max(1, int(page or 1))
    limit_n = clamp_limit(str(limit), minimum=1, maximum=200)
    skip_n = (page_n - 1) * limit_n
    try:
        result = _audit().list(
            actor_name=(user or "").strip() or None,
            action=(action or "").strip() or None,
            since=_audit_since(act_days),
            limit=limit_n,
            skip=skip_n,
        )
    except AuditUnavailable as exc:
        return _ok(
            rows=[],
            total=0,
            page=page_n,
            page_size=limit_n,
            days=act_days,
            enabled=False,
            message=str(exc),
        )
    return _ok(
        rows=result["rows"],
        total=result["total"],
        page=page_n,
        page_size=limit_n,
        days=act_days,
        enabled=True,
    )


@app.get(
    "/api/audit/actors",
    tags=["audit"],
    summary="Per-user audit summary",
)
def audit_actors(
    days: int = Query(30, description="Window in days (max 30)"),
    limit: int = Query(50, description="Max actors 1–200"),
) -> Dict[str, Any]:
    """Per-user event counts over the window (admin only)."""
    act_days = max(1, min(int(days or AUDIT_MAX_DAYS), AUDIT_MAX_DAYS))
    limit_n = clamp_limit(str(limit), minimum=1, maximum=200)
    try:
        rows = _audit().actors_summary(since=_audit_since(act_days), limit=limit_n)
    except AuditUnavailable as exc:
        return _ok(actors=[], days=act_days, enabled=False, message=str(exc))
    return _ok(actors=rows, days=act_days, enabled=True)


# ── Connection tests ──────────────────────────────────────────────────────
def _run_one_test(cfg: Config, target: str) -> Dict[str, Any]:
    """Run a single backend test and return a result dict."""
    if target == "mongo":
        if not cfg.is_mongo_configured():
            return {"target": "mongo", "ok": False, "message": "MongoDB URI is not set."}
        md = diagnose_mongo(cfg)
        msg = md.message()
        if not md.ok and md.hint:
            msg += "\n" + md.hint
        return {"target": "mongo", "ok": md.ok, "message": msg}
    if target == "r2":
        if not cfg.is_r2_configured():
            return {
                "target": "r2",
                "ok": False,
                "message": "R2 is not fully configured (account id, access key id, secret access key).",
            }
        try:
            r2 = R2Client(cfg)
            rd = r2.diagnose()
            return {"target": "r2", "ok": rd.ok, "message": rd.message()}
        except R2Error as exc:
            return {"target": "r2", "ok": False, "message": f"✗ R2 error: {exc}"}
        except Exception as exc:  # noqa: BLE001
            return {"target": "r2", "ok": False, "message": f"✗ R2 error: {exc}"}
    if target == "embedding":
        return {"target": "embedding", **diagnose_embedding(cfg)}
    return {"target": target, "ok": False, "message": f"Unknown test target: {target}"}


@app.post("/api/test")
def test_connections(body: TestBody) -> Dict[str, Any]:
    """Test one backend ('mongo' / 'r2') or 'all'. Returns per-backend results."""
    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError as exc:
        return _err(f"Could not read config: {exc}")

    target = (body.target or "all").strip().lower()
    if target not in ("mongo", "r2", "embedding", "all"):
        return _err(f"Unknown test target: {target}")
    targets = ["mongo", "r2"] if target == "all" else [target]
    if target == "all" and (cfg.embedding_provider or "none").strip().lower() != "none":
        targets.append("embedding")

    # Validate required fields up front for a friendlier message.
    missing: List[str] = []
    if "mongo" in targets and not cfg.is_mongo_configured():
        missing.append("MONGODB_URI")
    if "r2" in targets and not cfg.is_r2_configured():
        missing += ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
    if missing:
        return _err(f"Missing required for this test: {', '.join(missing)}", missing=missing)

    results = [_run_one_test(cfg, t) for t in targets]
    all_ok = all(r["ok"] for r in results)
    return _ok(results=results, all_ok=all_ok)


# ── Memories ──────────────────────────────────────────────────────────────
def _store() -> MemoryStore:
    """Load a MemoryStore, translating config errors into a clean marker.

    The endpoint wraps the result and converts this into ``ok: false``.
    """
    return MemoryStore(Config.load())


def _access_context(
    request: Request, *, allow_tag_manage: bool = False,
) -> Optional[MemoryAccessContext]:
    """Build the store-facing authorization context for this request."""
    identity = getattr(request.state, "auth", None)
    if identity is None:
        return None
    alternatives = (
        {"memory:write": ("memory:write", "tag:manage")}
        if allow_tag_manage else None
    )
    return MemoryAccessContext(identity, scope_alternatives=alternatives)


def _owner_filter(request: Request) -> Optional[str]:
    """Owner filter for the caller, or None when they may see all memories.

    Admin sessions and "all" tokens return None; an "own" token returns its
    token id so the store restricts results to memories it created.
    """
    identity = getattr(request.state, "auth", None)
    if identity is None:
        return None
    try:
        return identity.memory_owner()
    except AttributeError:
        return None


def _owns(identity: Any, doc: Dict[str, Any]) -> bool:
    """Whether ``identity`` may touch ``doc`` under own/all (not allowlists)."""
    owner = memory_owner(identity)
    return owner is None or (doc.get("owner") or None) == owner


def _allowlists(identity: Any) -> tuple:
    """Project, tag, and memory-scope allowlists. Empty means unrestricted."""
    return _policy_allowlists(identity)


def _token_constraint(identity: Any) -> Optional[Dict[str, Any]]:
    """Mongo match that ANDs a token allowlist onto list/search queries."""
    return memory_constraint(identity)


def _within_limits(identity: Any, doc: Dict[str, Any]) -> bool:
    """True when ``doc`` sits inside the token allowlists (OR on tags)."""
    return _policy_within_limits(identity, doc)


def _can_touch(identity: Any, doc: Dict[str, Any]) -> bool:
    """Own/all plus allowlists. Used for get, write, delete, and archive."""
    return can_access(identity, doc)


def _explicit_limit_error(
    identity: Any,
    *,
    project: Optional[str] = None,
    scope: Optional[str] = None,
    tags: Optional[List[str]] = None,
) -> Optional[JSONResponse]:
    """403 when the caller asks for a workspace, scope, or tag outside access."""
    try:
        MemoryAccessContext(identity).assert_filters(
            project=project, scope=scope, tags=tags
        )
    except AccessDenied as exc:
        return _forbidden(str(exc))
    return None


def _write_limit_error(
    identity: Any,
    *,
    project: Optional[str],
    scope: Optional[str],
    tags: Optional[List[str]],
    workspace_slug: Optional[str] = None,
) -> Optional[JSONResponse]:
    """403 when a store or update would land outside the token allowlists."""
    try:
        values = {"project": project, "scope": scope, "tags": list(tags or [])}
        if organization.auth_enabled() and workspace_slug is not None:
            values.update(organization.canonical_fields(workspace_slug, list(tags or [])))
        MemoryAccessContext(identity).assert_write(values)
    except AccessDenied as exc:
        return _forbidden(str(exc))
    return None


def _forbidden(message: str = "Forbidden: not your memory") -> JSONResponse:
    """403 for an ownership violation (matches the auth layer's status codes)."""
    return JSONResponse(status_code=403, content=_err(message))


def _bad_request(message: str) -> JSONResponse:
    return JSONResponse(status_code=400, content=_err(message))


def _precondition_failed(message: str) -> JSONResponse:
    return JSONResponse(status_code=412, content=_err(message))


BATCH_MAX_IDS = 50


def _parse_if_match(raw: Optional[str]) -> tuple:
    """Return (expected_version, expected_etag) from an If-Match header.

    Per RFC 7232, ``If-Match: *`` just requires the resource to exist (the
    404 path covers that), so it is treated as no precondition here.
    """
    if not raw or not str(raw).strip():
        return None, None
    s = str(raw).strip()
    if s.startswith("W/"):
        s = s[2:].strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    if s == "*":
        return None, None
    if s.isdigit():
        return int(s), None
    return None, s


def _actor_owner(request: Request) -> Optional[str]:
    """The owner string to stamp on a newly created memory."""
    identity = getattr(request.state, "auth", None)
    if identity is None:
        return None
    kind = getattr(identity, "kind", None)
    if kind in {"token", "oauth", "user"}:
        # REST and remote MCP share a stable create-owner stamp, even for
        # all-access tokens whose read filter itself has no owner restriction.
        return memory_write_owner(identity)
    return getattr(identity, "name", None) or "admin"


def _parse_since(days: Optional[int], since: Optional[str]) -> Optional[datetime]:
    if since:
        try:
            return datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError:
            return None
    if days is not None and int(days) > 0:
        return datetime.now(timezone.utc) - timedelta(days=int(days))
    return None


def _fire_webhook(event: str, payload: Dict[str, Any]) -> None:
    """Best-effort async POST to every matching webhook target.

    Targets are the env URL plus the admin-managed webhooks (each with its own
    event filter and optional secret) -- so this fires whenever *any* target
    matches, not only when MEMORY_WEBHOOK_URL is set. Never raises.
    """
    from .. import webhooks

    threading.Thread(target=webhooks.fire, args=(event, payload), daemon=True).start()


@app.get("/api/webhooks", tags=["meta"], summary="Webhook status + recent deliveries")
def webhooks_status() -> Dict[str, Any]:
    """Configured webhook targets and the recent delivery log."""
    from .. import webhooks

    return _ok(
        configured=bool(webhooks.webhook_url()),
        env_url_set=bool(webhooks.webhook_url()),
        managed=webhooks.WebhookStore().list(),
        events=list(webhooks.WEBHOOK_EVENTS),
        recent=webhooks.recent(20),
    )


class WebhookCreateBody(BaseModel):
    url: str
    events: Optional[List[str]] = None  # empty/omit = all events
    enabled: bool = True
    # optional; sent to the target as X-Webhook-Secret, never echoed back
    secret: Optional[str] = None


class WebhookUpdateBody(BaseModel):
    url: Optional[str] = None
    events: Optional[List[str]] = None
    enabled: Optional[bool] = None
    # None keeps the stored secret; "" clears it; a value replaces it
    secret: Optional[str] = None


@app.post("/api/webhooks", tags=["meta"], summary="Add a managed webhook")
def webhooks_add(body: WebhookCreateBody, request: Request) -> Dict[str, Any]:
    """Register a webhook URL deliveries are fanned out to (admin only)."""
    from .. import webhooks

    try:
        hook = webhooks.WebhookStore().add(
            body.url, events=body.events, enabled=body.enabled, secret=body.secret
        )
    except ValueError as exc:
        return _bad_request(str(exc))
    _record_audit(
        request,
        action="webhook.created",
        resource_type="webhook",
        resource_id=hook["id"],
        details={"url": hook["url"], "events": hook["events"]},
    )
    return _ok(webhook=hook)


@app.patch("/api/webhooks/{hook_id}", tags=["meta"], summary="Edit a managed webhook")
def webhooks_update(hook_id: str, body: WebhookUpdateBody, request: Request) -> Dict[str, Any]:
    """Change URL / event filter / enabled flag (admin only)."""
    from .. import webhooks

    try:
        hook = webhooks.WebhookStore().update(
            hook_id, url=body.url, events=body.events, enabled=body.enabled,
            secret=body.secret,
        )
    except ValueError as exc:
        return _bad_request(str(exc))
    if hook is None:
        return _err(f"Not found: webhook {hook_id}")
    _record_audit(
        request,
        action="webhook.updated",
        resource_type="webhook",
        resource_id=hook_id,
        details={"enabled": hook["enabled"], "events": hook["events"]},
    )
    return _ok(webhook=hook)


@app.delete("/api/webhooks/{hook_id}", tags=["meta"], summary="Delete a managed webhook")
def webhooks_delete(hook_id: str, request: Request) -> Dict[str, Any]:
    from .. import webhooks

    if not webhooks.WebhookStore().delete(hook_id):
        return _err(f"Not found: webhook {hook_id}")
    _record_audit(
        request, action="webhook.deleted", resource_type="webhook", resource_id=hook_id
    )
    return _ok(deleted=True, id=hook_id)


@app.post("/api/webhooks/test", tags=["meta"], summary="Send a test webhook")
def webhooks_test(request: Request) -> Dict[str, Any]:
    """Fire a test event to every target and return the delivery results."""
    from .. import webhooks

    results = webhooks.fire("test", {"message": "memory webhook test"})
    _record_audit(
        request,
        action="webhook.test",
        resource_type="webhook",
        details={"ok": all(r.get("ok") for r in results)},
    )
    return _ok(deliveries=results)


@app.post(
    "/api/webhooks/{hook_id}/test", tags=["meta"], summary="Test one managed webhook"
)
def webhooks_test_one(hook_id: str, request: Request) -> Dict[str, Any]:
    """Fire a test event to this webhook only (admin only)."""
    from .. import webhooks

    hook = webhooks.WebhookStore().get(hook_id)
    if hook is None:
        return _err(f"Not found: webhook {hook_id}")
    results = webhooks.fire(
        "test", {"message": "memory webhook test"}, only=[{**hook, "source": "db"}]
    )
    _record_audit(
        request,
        action="webhook.test",
        resource_type="webhook",
        resource_id=hook_id,
        details={"ok": results[0].get("ok") if results else False},
    )
    return _ok(deliveries=results)


@app.get(
    "/api/memories",
    tags=["memories"],
    summary="List or search memories",
    response_description="Paginated memory previews",
)
def list_memories(
    request: Request,
    q: str = Query("", description="Full-text search; empty = recent list"),
    type: Optional[str] = Query(None, description="Filter by type"),
    scope: Optional[str] = Query(None, description="Filter by scope"),
    agent: Optional[str] = Query(None, description="Filter by agent name"),
    tag: Optional[List[str]] = Query(
        None, description="Filter by tag (repeatable; OR match)"
    ),
    project: Optional[str] = Query(None, description="Legacy project filter"),
    workspace: Optional[str] = Query(None, description="Filter by canonical workspace or alias"),
    tag_match: str = Query("any", description="Tag matching: any | all"),
    include_archived_workspaces: bool = Query(False, description="Include archived workspace data in unscoped results"),
    days: Optional[int] = Query(None, description="Only memories from last N days"),
    since: Optional[str] = Query(None, description="ISO datetime lower bound"),
    status: str = Query("active", description="Lifecycle: active | archived | all"),
    mode: str = Query("hybrid", description="Search mode: keyword | semantic | hybrid"),
    limit: int = Query(20, description="Page size 1–200"),
    page: int = Query(1, description="1-based page (offset mode)"),
    skip: Optional[int] = Query(None, description="Absolute offset"),
    after: Optional[str] = Query(
        None, description="Cursor from previous page (list mode; preferred for large sets)"
    ),
) -> Dict[str, Any]:
    """Search (when ``q`` is non-empty) or list memories with filters.

    Pagination: ``page``+``limit``, or ``skip``, or cursor ``after`` (list only).
    Invalid type/scope/status/mode/tag/project values return HTTP 400.
    """
    limit = clamp_limit(str(limit), minimum=1, maximum=200)
    page_n = max(1, int(page or 1))
    if skip is not None:
        skip_n = max(0, int(skip))
        page_n = (skip_n // limit) + 1
    else:
        skip_n = (page_n - 1) * limit
    type_v = None if type in (None, "", "all") else type
    if type_v and not is_valid_type(type_v):
        return _bad_request(f"invalid type: {type_v}")
    scope_v = None if scope in (None, "", "all") else scope
    if scope_v and not is_valid_scope(scope_v):
        return _bad_request(f"invalid scope: {scope_v}")
    agent_v = None if agent in (None, "", "all") else agent
    tags_v: Optional[List[str]] = None
    if tag is not None:
        tags_v = [t.strip() for t in tag if t and str(t).strip()]
        if not tags_v:
            return _bad_request("invalid tag: empty")
    tag_match_v = (tag_match or "any").strip().lower()
    if tag_match_v not in ("any", "all"):
        return _bad_request("invalid tag_match: use any or all")
    project_v = None
    if project is not None:
        project_v = project.strip()
        if not project_v:
            return _bad_request("invalid project: empty")
    workspace_v = None
    if workspace is not None:
        workspace_v = workspace.strip()
        if not workspace_v:
            return _bad_request("invalid workspace: empty")
    status_v = (status or "active").strip().lower()
    if status_v not in ("active", "archived", "all"):
        return _bad_request("invalid status: use active, archived, or all")
    mode_v = (mode or "hybrid").strip().lower()
    if mode_v not in ("keyword", "semantic", "hybrid"):
        return _bad_request("invalid mode: use keyword, semantic, or hybrid")
    identity = getattr(request.state, "auth", None)
    limited = _explicit_limit_error(
        identity,
        project=(project_v or workspace_v) if not organization.auth_enabled() else None,
        scope=scope_v, tags=tags_v,
    )
    if limited is not None:
        return limited
    owner = _owner_filter(request)
    constraint = _token_constraint(identity)
    since_dt = _parse_since(days, since)
    query = (q or "").strip()
    try:
        store = _store()
        store.resolve_workspace_input(workspace_v, project_v, allow_unassigned=True)
        total = store.count(
            query=query,
            tags=tags_v,
            tag_match=tag_match_v,
            scope=scope_v,
            project=project_v,
            workspace=workspace_v,
            type=type_v,
            agent=agent_v,
            since=since_dt,
            owner=owner,
            status=status_v,
            constraint=constraint,
            access=_access_context(request),
            include_archived_workspaces=include_archived_workspaces,
        )
        if query:
            rows = store.search(
                query,
                tags=tags_v,
                tag_match=tag_match_v,
                scope=scope_v,
                project=project_v,
                workspace=workspace_v,
                type=type_v,
                agent=agent_v,
                since=since_dt,
                limit=limit,
                skip=skip_n,
                owner=owner,
                status=status_v,
                mode=mode_v,
                constraint=constraint,
                access=_access_context(request),
                include_archived_workspaces=include_archived_workspaces,
            )
            next_cursor = None
        else:
            rows = store.list(
                tags=tags_v,
                tag_match=tag_match_v,
                scope=scope_v,
                project=project_v,
                workspace=workspace_v,
                type=type_v,
                agent=agent_v,
                since=since_dt,
                limit=limit,
                skip=skip_n if not after else 0,
                after=after,
                owner=owner,
                status=status_v,
                constraint=constraint,
                access=_access_context(request),
                include_archived_workspaces=include_archived_workspaces,
            )
            next_cursor = encode_cursor(rows[-1]) if rows else None
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except organization.OrganizationValidationError as exc:
        return _bad_request(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    total_pages = max(1, (total + limit - 1) // limit) if total else 1
    if total == 0:
        total_pages = 1
    has_next = (
        bool(next_cursor) and len(rows) >= limit
        if after or (not query and next_cursor)
        else page_n < total_pages and total > 0
    )
    return _ok(
        rows=rows,
        count=len(rows),
        total=total,
        page=page_n,
        page_size=limit,
        total_pages=total_pages,
        has_prev=page_n > 1 and not after,
        has_next=has_next,
        next_cursor=next_cursor if has_next else None,
    )


@app.post(
    "/api/memories",
    tags=["memories"],
    summary="Store a memory",
    response_description="Created memory document",
)
def store_memory(body: StoreMemoryBody, request: Request) -> Dict[str, Any]:
    """Store a new memory (R2 content + Mongo index).

    Example body::

        {"title":"Use JWT","type":"decision","tags":["auth"],"content":"RS256…"}
    """
    content = (body.content or "").strip()
    if not content:
        return _err("content is required")
    if body.metadata is not None and not isinstance(body.metadata, dict):
        return _bad_request("metadata must be an object")
    tags = [t.strip() for t in (body.tags or []) if t and t.strip()]
    scope = (body.scope or "").strip() or None
    project = (body.project or "").strip() or None
    workspace = (body.workspace or "").strip() or None
    if body.workspace is not None and workspace is None:
        return _bad_request("invalid workspace: empty")
    try:
        store = _store()
        resolved_workspace = store.resolve_workspace_input(workspace, project)
        eff_scope = scope or store.default_scope
        denied = _write_limit_error(
            getattr(request.state, "auth", None),
            project=project,
            scope=eff_scope,
            tags=tags,
            workspace_slug=resolved_workspace,
        )
        if denied is not None:
            return denied
        doc = store.store(
            content=content,
            title=(body.title or "").strip() or None,
            type=(body.type or "").strip() or "note",
            tags=tags,
            scope=scope,
            agent=(body.agent or "").strip() or None,
            project=project,
            workspace=workspace,
            memory_id=(body.memory_id or "").strip() or None,
            owner=_actor_owner(request),
            metadata=body.metadata,
            access=_access_context(request),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except organization.OrganizationValidationError as exc:
        return _bad_request(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    title = (doc.get("title") or "").strip()
    _record_audit(
        request,
        action="memory.store",
        resource_type="memory",
        resource_id=doc.get("id"),
        details={
            "type": doc.get("type"),
            "scope": doc.get("scope"),
            **({"title": title[:MAX_TITLE]} if title else {}),
            "tag_count": len(tags),
        },
    )
    _fire_webhook("memory.stored", {"id": doc.get("id"), "title": doc.get("title"), "type": doc.get("type")})
    if "llm-board-pick" in (doc.get("tags") or []):
        # the one-label bridge to the LLM Board: a note tagged llm-board-pick
        # becomes a card there. The board webhook unwraps the
        # {"event", "payload"} envelope and maps content -> description.
        _fire_webhook(
            "llm-board-pick",
            {
                "note_id": doc.get("id"),
                "title": doc.get("title") or "(untitled)",
                "content": doc.get("content") or "",
                "tags": [t for t in (doc.get("tags") or []) if t != "llm-board-pick"],
                "project": doc.get("project"),
                "actor": doc.get("agent"),
            },
        )
    return _ok(memory=doc)


@app.patch(
    "/api/memories/{memory_id}",
    tags=["memories"],
    summary="Update a memory",
)
def update_memory(
    memory_id: str,
    body: UpdateMemoryBody,
    request: Request,
    if_match: Optional[str] = Header(None),
) -> Dict[str, Any]:
    """Update fields on an existing memory (only provided fields change).

    Optional compare-and-swap: ``If-Match`` (version integer or R2 ETag) or
    body ``expected_version``. Mismatch → HTTP 412.
    """
    if body.metadata is not None and not isinstance(body.metadata, dict):
        return _bad_request("metadata must be an object")
    tags = None
    if body.tags is not None:
        tags = [t.strip() for t in body.tags if t and t.strip()]
    hdr_ver, hdr_etag = _parse_if_match(if_match)
    body_ver = body.expected_version
    if hdr_ver is not None and body_ver is not None and int(hdr_ver) != int(body_ver):
        return _bad_request("If-Match version and expected_version disagree")
    expected_version = hdr_ver if hdr_ver is not None else body_ver
    expected_etag = hdr_etag
    if body.workspace is not None and not body.workspace.strip():
        return _bad_request("invalid workspace: empty")
    try:
        store = _store()
        existing = store.get(
            memory_id, include_content=False, access=_access_context(request)
        )
        identity = getattr(request.state, "auth", None)
        if not _can_touch(identity, existing):
            return _forbidden()
        existing_workspace = existing.get("workspace_slug")
        workspace_input = body.workspace if body.workspace is not None else existing_workspace
        project_input = body.project if body.project is not None else (
            existing.get("project") if "workspace_slug" not in existing else None
        )
        resolved_workspace = store.resolve_workspace_input(workspace_input, project_input)
        next_project = body.project if body.project is not None else existing.get("project")
        next_scope = body.scope if body.scope is not None else existing.get("scope")
        next_tags = tags if tags is not None else list(existing.get("tags") or [])
        denied = _write_limit_error(
            identity, project=next_project, scope=next_scope, tags=next_tags,
            workspace_slug=resolved_workspace,
        )
        if denied is not None:
            return denied
        doc = store.update(
            memory_id,
            content=body.content,
            title=body.title,
            type=body.type,
            tags=tags,
            scope=body.scope,
            agent=body.agent,
            project=body.project,
            workspace=body.workspace,
            expected_version=expected_version,
            expected_etag=expected_etag,
            metadata=body.metadata,
            access=_access_context(request),
        )
    except Conflict as exc:
        return _precondition_failed(str(exc))
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except organization.OrganizationValidationError as exc:
        return _bad_request(str(exc))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    title = (doc.get("title") or "").strip()
    _record_audit(
        request,
        action="memory.update",
        resource_type="memory",
        resource_id=memory_id,
        details={**({"title": title[:MAX_TITLE]} if title else {})},
    )
    _fire_webhook("memory.updated", {"id": memory_id})
    return _ok(memory=doc)


@app.post("/api/memories/bulk-delete", tags=["memories"], summary="Bulk delete")
def bulk_delete(body: BulkDeleteBody, request: Request) -> Dict[str, Any]:
    """Delete many memories by id. Requires ``memory:delete``."""
    ids = [i.strip() for i in (body.ids or []) if i and i.strip()]
    if not ids:
        return _err("ids is required")
    identity = getattr(request.state, "auth", None)
    deleted: List[str] = []
    errors: List[Dict[str, str]] = []
    try:
        store = _store()
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    for mid in ids:
        try:
            existing = store.get(
                mid, include_content=False, access=_access_context(request)
            )
            if not _can_touch(identity, existing):
                errors.append({"id": mid, "error": "forbidden"})
                continue
            store.delete(mid, access=_access_context(request))
            deleted.append(mid)
        except AccessDenied:
            errors.append({"id": mid, "error": "forbidden"})
        except NotFound:
            errors.append({"id": mid, "error": "not found"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": mid, "error": str(exc)})
    if deleted:
        _record_audit(
            request,
            action="memory.bulk_delete",
            resource_type="memory",
            details={"count": len(deleted)},
        )
        _fire_webhook("memory.bulk_deleted", {"ids": deleted})
    return _ok(deleted=deleted, errors=errors, count=len(deleted))


def _bulk_archive(body: BulkDeleteBody, request: Request, *, archived: bool) -> Dict[str, Any]:
    ids = [i.strip() for i in (body.ids or []) if i and i.strip()]
    if not ids:
        return _err("ids is required")
    identity = getattr(request.state, "auth", None)
    changed: List[str] = []
    errors: List[Dict[str, str]] = []
    try:
        store = _store()
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    for mid in ids:
        try:
            existing = store.get(
                mid, include_content=False, access=_access_context(request)
            )
            if not _can_touch(identity, existing):
                errors.append({"id": mid, "error": "forbidden"})
                continue
            store.archive(mid, access=_access_context(request)) if archived else store.unarchive(mid, access=_access_context(request))
            changed.append(mid)
        except AccessDenied:
            errors.append({"id": mid, "error": "forbidden"})
        except NotFound:
            errors.append({"id": mid, "error": "not found"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": mid, "error": str(exc)})
    if changed:
        action = "memory.bulk_archive" if archived else "memory.bulk_unarchive"
        _record_audit(request, action=action, resource_type="memory", details={"count": len(changed)})
        _fire_webhook("memory.bulk_archived" if archived else "memory.bulk_unarchived", {"ids": changed})
    return _ok(
        archived=changed if archived else [],
        unarchived=[] if archived else changed,
        errors=errors,
        count=len(changed),
    )


@app.post("/api/memories/bulk-archive", tags=["memories"], summary="Bulk archive")
def bulk_archive(body: BulkDeleteBody, request: Request) -> Dict[str, Any]:
    """Archive many memories (soft-delete). Requires ``memory:write``."""
    return _bulk_archive(body, request, archived=True)


@app.post("/api/memories/bulk-unarchive", tags=["memories"], summary="Bulk unarchive")
def bulk_unarchive(body: BulkDeleteBody, request: Request) -> Dict[str, Any]:
    """Restore many archived memories. Requires ``memory:write``."""
    return _bulk_archive(body, request, archived=False)


@app.post("/api/memories/purge-archived", tags=["memories"], summary="Purge archived memories")
def purge_archived(
    request: Request,
    days: Optional[int] = Query(None, description="Only purge archived older than N days"),
) -> Dict[str, Any]:
    """Permanently delete archived memories (optionally older than N days)."""
    before = None
    if days is not None and int(days) > 0:
        before = datetime.now(timezone.utc) - timedelta(days=int(days))
    try:
        identity = getattr(request.state, "auth", None)
        count = _store().purge_archived(
            before=before,
            owner=_owner_filter(request),
            constraint=_token_constraint(identity),
            access=_access_context(request),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    _record_audit(
        request,
        action="memory.purge_archived",
        resource_type="memory",
        details={"count": count, "older_than_days": days},
    )
    _fire_webhook("memory.purged", {"count": count})
    return _ok(purged=count)


@app.post("/api/memories/{memory_id}/archive", tags=["memories"], summary="Archive a memory")
def archive_memory(memory_id: str, request: Request) -> Dict[str, Any]:
    """Soft-delete: hide from default views; content stays (recoverable)."""
    return _set_archived(memory_id, request, archived=True)


@app.post("/api/memories/{memory_id}/unarchive", tags=["memories"], summary="Unarchive a memory")
def unarchive_memory(memory_id: str, request: Request) -> Dict[str, Any]:
    """Restore an archived memory to the active set."""
    return _set_archived(memory_id, request, archived=False)


def _set_archived(memory_id: str, request: Request, *, archived: bool) -> Dict[str, Any]:
    try:
        store = _store()
        existing = store.get(
            memory_id, include_content=False, access=_access_context(request)
        )
        if not _can_touch(getattr(request.state, "auth", None), existing):
            return _forbidden()
        doc = store.archive(memory_id, access=_access_context(request)) if archived else store.unarchive(memory_id, access=_access_context(request))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    action = "memory.archive" if archived else "memory.unarchive"
    _record_audit(request, action=action, resource_type="memory", resource_id=memory_id)
    _fire_webhook("memory.archived" if archived else "memory.unarchived", {"id": memory_id})
    return _ok(memory=doc)


# ── Version history ───────────────────────────────────────────────────────
def _require_owner(memory_id: str, request: Request) -> Optional[Response]:
    """Return a 403 response if the caller doesn't own the memory, else None."""
    store = _store()
    try:
        doc = store.get(
            memory_id, include_content=False, access=_access_context(request)
        )
    except AccessDenied as exc:
        return _forbidden(str(exc))
    if not _can_touch(getattr(request.state, "auth", None), doc):
        return _forbidden()
    return None


@app.get(
    "/api/memories/{memory_id}/history",
    tags=["memories"],
    summary="Memory version history",
)
def memory_history(
    memory_id: str,
    request: Request,
    limit: int = Query(20, ge=1, le=200, description="Max versions"),
) -> Dict[str, Any]:
    """Past versions of a memory (metadata only), newest first."""
    try:
        denied = _require_owner(memory_id, request)
        if denied is not None:
            return denied
        rows = _store().history(memory_id, limit=limit, access=_access_context(request))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(versions=rows)


@app.get(
    "/api/memories/{memory_id}/history/{version}",
    tags=["memories"],
    summary="A past memory version",
)
def memory_version(memory_id: str, version: int, request: Request) -> Dict[str, Any]:
    """Full snapshot of one past version (including content)."""
    try:
        denied = _require_owner(memory_id, request)
        if denied is not None:
            return denied
        snap = _store().get_version(
            memory_id, version, access=_access_context(request)
        )
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(version=snap)


@app.post(
    "/api/memories/{memory_id}/restore",
    tags=["memories"],
    summary="Restore a past version",
)
def memory_restore(memory_id: str, request: Request, body: RestoreBody) -> Dict[str, Any]:
    """Restore a past version as the current one (the current state is snapshotted)."""
    try:
        denied = _require_owner(memory_id, request)
        if denied is not None:
            return denied
        doc = _store().restore(
            memory_id, body.version, access=_access_context(request)
        )
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    _record_audit(
        request,
        action="memory.restore",
        resource_type="memory",
        resource_id=memory_id,
        details={"version": body.version},
    )
    _fire_webhook("memory.restored", {"id": memory_id, "version": body.version})
    return _ok(memory=doc)


# ── Links + graph ─────────────────────────────────────────────────────────
def _link_apply(memory_id: str, request: Request, related_id: str, *, add: bool) -> Dict[str, Any]:
    try:
        denied = _require_owner(memory_id, request)
        if denied is not None:
            return denied
        denied = _require_owner(related_id, request)
        if denied is not None:
            return denied
        store = _store()
        doc = (
            store.link(memory_id, related_id, access=_access_context(request))
            if add else store.unlink(memory_id, related_id, access=_access_context(request))
        )
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    _record_audit(
        request,
        action="memory.link" if add else "memory.unlink",
        resource_type="memory",
        resource_id=memory_id,
        details={"to": related_id},
    )
    return _ok(memory=doc)


@app.post("/api/memories/{memory_id}/link", tags=["memories"], summary="Link two memories")
def memory_link(memory_id: str, request: Request, body: LinkBody) -> Dict[str, Any]:
    rid = (body.related_id or "").strip()
    if not rid:
        return _err("related_id is required")
    return _link_apply(memory_id, request, rid, add=True)


@app.post(
    "/api/memories/{memory_id}/unlink", tags=["memories"], summary="Remove a memory link"
)
def memory_unlink(memory_id: str, request: Request, body: LinkBody) -> Dict[str, Any]:
    rid = (body.related_id or "").strip()
    if not rid:
        return _err("related_id is required")
    return _link_apply(memory_id, request, rid, add=False)


@app.get(
    "/api/memories/{memory_id}/related", tags=["memories"], summary="Linked memories"
)
def memory_related(memory_id: str, request: Request) -> Dict[str, Any]:
    try:
        denied = _require_owner(memory_id, request)
        if denied is not None:
            return denied
        identity = getattr(request.state, "auth", None)
        rows = _store().related(
            memory_id,
            owner=memory_owner(identity),
            constraint=memory_constraint(identity),
            access=_access_context(request),
        )
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(related=rows)


@app.get("/api/graph", tags=["memories"], summary="Memory link graph")
def memory_graph(
    request: Request,
    workspace: Optional[str] = Query(None, description="Filter by workspace"),
    include_archived_workspaces: bool = Query(False),
    status: str = Query("active", description="Lifecycle: active | archived | all"),
) -> Dict[str, Any]:
    """Nodes + edges for the link graph (owner-scoped)."""
    status_v = (status or "active").strip().lower()
    if status_v not in ("active", "archived", "all"):
        return _bad_request("invalid status: use active, archived, or all")
    try:
        identity = getattr(request.state, "auth", None)
        store = _store()
        store.resolve_workspace_input(workspace, None, allow_unassigned=True)
        g = store.graph(
            workspace=workspace,
            owner=_owner_filter(request),
            status=status_v,
            constraint=_token_constraint(identity),
            include_archived_workspaces=include_archived_workspaces,
            access=_access_context(request),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except organization.OrganizationValidationError as exc:
        return _bad_request(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(graph=g)


# ── Tags ──────────────────────────────────────────────────────────────────
@app.get("/api/tags", tags=["memories"], summary="List tags with counts")
def list_tags(request: Request) -> Dict[str, Any]:
    try:
        identity = getattr(request.state, "auth", None)
        tags = _store().list_tags(
            owner=_owner_filter(request), constraint=_token_constraint(identity),
            access=_access_context(request),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(tags=tags)


@app.post("/api/tags/rename", tags=["memories"], summary="Rename/merge a tag")
def rename_tag(body: TagRenameBody, request: Request) -> Dict[str, Any]:
    try:
        identity = getattr(request.state, "auth", None)
        count = _store().rename_tag(
            body.from_tag,
            body.to_tag,
            owner=_owner_filter(request),
            constraint=_token_constraint(identity),
            access=_access_context(request, allow_tag_manage=True),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    _record_audit(
        request,
        action="memory.tag_rename",
        resource_type="memory",
        details={"from": (body.from_tag or "").strip(), "to": (body.to_tag or "").strip(), "count": count},
    )
    _fire_webhook("memory.tag_renamed", {"from": body.from_tag, "to": body.to_tag, "count": count})
    return _ok(count=count)


@app.post("/api/tags/delete", tags=["memories"], summary="Delete a tag everywhere")
def delete_tag(body: TagDeleteBody, request: Request) -> Dict[str, Any]:
    try:
        identity = getattr(request.state, "auth", None)
        count = _store().delete_tag(
            body.tag,
            owner=_owner_filter(request),
            constraint=_token_constraint(identity),
            access=_access_context(request, allow_tag_manage=True),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    _record_audit(
        request,
        action="memory.tag_delete",
        resource_type="memory",
        details={"tag": (body.tag or "").strip(), "count": count},
    )
    _fire_webhook("memory.tag_deleted", {"tag": body.tag, "count": count})
    return _ok(count=count)


@app.post("/api/memories/bulk-edit", tags=["memories"], summary="Bulk edit memories")
def bulk_edit(body: BulkEditBody, request: Request) -> Dict[str, Any]:
    ids = [i.strip() for i in (body.ids or []) if i and i.strip()]
    if not ids:
        return _err("ids is required")
    identity = getattr(request.state, "auth", None)
    new_scope = (body.scope or "").strip() or None
    new_project = body.project
    new_workspace = (body.workspace or "").strip() or None
    if body.workspace is not None and new_workspace is None:
        return _bad_request("invalid workspace: empty")
    projects, _allowed_tags, scopes = _allowlists(identity)
    if (
        isinstance(new_project, str) and projects
        and not organization.auth_enabled()
        and (new_project.strip() or None) not in projects
    ):
        return _forbidden("Forbidden: project not allowed for this token")
    if new_scope and scopes and new_scope not in scopes:
        return _forbidden(f"Forbidden: scope {new_scope} not allowed for this token")
    add = [t.strip() for t in (body.add_tags or []) if t and str(t).strip()]
    remove = {(t or "").strip() for t in (body.remove_tags or []) if t and str(t).strip()}
    try:
        store = _store()
        store.resolve_workspace_input(new_workspace, new_project)
        allowed: List[str] = []
        skipped: List[Dict[str, str]] = []
        for mid in ids:
            try:
                existing = store.get(
                    mid, include_content=False, access=_access_context(request)
                )
            except NotFound:
                skipped.append({"id": mid, "error": "not found"})
                continue
            if not _can_touch(identity, existing):
                skipped.append({"id": mid, "error": "forbidden"})
                continue
            tags = [t for t in (existing.get("tags") or []) if t not in remove]
            for tag in add:
                if tag not in tags:
                    tags.append(tag)
            existing_workspace = existing.get("workspace_slug")
            workspace_input = new_workspace if new_workspace is not None else existing_workspace
            project_input = new_project if new_project is not None else (
                existing.get("project") if "workspace_slug" not in existing else None
            )
            resolved_workspace = store.resolve_workspace_input(workspace_input, project_input)
            project = new_project if new_project is not None else existing.get("project")
            scope = new_scope if new_scope is not None else existing.get("scope")
            values = {"project": project, "scope": scope, "tags": tags}
            if organization.auth_enabled() and resolved_workspace is not None:
                values.update(organization.canonical_fields(resolved_workspace, tags))
            try:
                MemoryAccessContext(identity).assert_write(values)
            except AccessDenied:
                skipped.append({"id": mid, "error": "forbidden"})
                continue
            allowed.append(mid)
        result = (
            store.bulk_edit(
                allowed,
                add_tags=body.add_tags,
                remove_tags=body.remove_tags,
                scope=new_scope,
                project=body.project,
                workspace=body.workspace,
                owner=_owner_filter(request),
                access=_access_context(request),
            )
            if allowed
            else {"updated": [], "errors": [], "count": 0}
        )
        result["errors"] = skipped + list(result.get("errors") or [])
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except organization.OrganizationValidationError as exc:
        return _bad_request(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    if result["count"]:
        _record_audit(
            request, action="memory.bulk_edit", resource_type="memory", details={"count": result["count"]}
        )
        _fire_webhook("memory.bulk_edited", {"ids": result["updated"]})
    return _ok(updated=result["updated"], errors=result["errors"], count=result["count"])


@app.get("/api/stats", tags=["memories"])
def stats(
    request: Request,
    workspace: Optional[str] = Query(None, description="Filter stats by workspace"),
    include_archived_workspaces: bool = Query(False),
) -> Dict[str, Any]:
    """Aggregate counts by type / scope / project for the dashboard."""
    try:
        identity = getattr(request.state, "auth", None)
        store = _store()
        store.resolve_workspace_input(workspace, None, allow_unassigned=True)
        result = store.stats(
            workspace=workspace,
            owner=_owner_filter(request), constraint=_token_constraint(identity),
            access=_access_context(request),
            include_archived_workspaces=include_archived_workspaces,
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except organization.OrganizationValidationError as exc:
        return _bad_request(str(exc))
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(stats=result)


@app.get(
    "/api/status",
    tags=["meta"],
    summary="Backend health strip (Mongo, R2, public URL)",
)
def system_status(
    quick: bool = Query(
        False,
        description="Skip live provider probes and deep dependency checks (faster dashboard load).",
    ),
) -> Dict[str, Any]:
    """Lightweight status for the dashboard (admin or any authenticated client).

    Informational only (always HTTP 200 so the dashboard can render each
    dependency); `/api/ready` is the 200/503 gate for orchestrators. Messages
    are stable hints — never raw exceptions or connection strings.
    """
    out: Dict[str, Any] = {
        "public_base": (os.environ.get("MEMORY_PUBLIC_BASE_URL") or "").strip() or None,
        "webhook_configured": bool((os.environ.get("MEMORY_WEBHOOK_URL") or "").strip()),
        "mongo": {"ok": False, "message": "not checked"},
        "r2": {"ok": False, "message": "not checked"},
        "semantic": {
            "configured": False,
            "model": "",
            "total": 0,
            "current": 0,
            "missing": 0,
            "stale": 0,
            "effective_mode": "keyword",
            "message": "configuration unavailable",
        },
    }
    mongo_hints = {
        "ok": "reachable",
        "auth": "authentication failed",
        "network": "unreachable (network/IP allowlist)",
        "config": "not configured",
    }
    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError:
        out["mongo"] = {"ok": False, "message": "configuration unavailable"}
        out["r2"] = {"ok": False, "message": "configuration unavailable"}
    else:
        if cfg.is_mongo_configured():
            try:
                if quick:
                    store = _store()
                    ok = store.ping()
                    out["mongo"] = {
                        "ok": ok,
                        "message": mongo_hints.get("ok" if ok else "network", "unavailable"),
                    }
                else:
                    md = diagnose_mongo(cfg)
                    out["mongo"] = {
                        "ok": md.ok,
                        "message": mongo_hints.get(md.status, "unavailable"),
                    }
            except Exception:  # noqa: BLE001 — status is informational
                log.warning("status: mongo check failed", exc_info=True)
                out["mongo"] = {"ok": False, "message": "unavailable"}
        else:
            out["mongo"] = {"ok": False, "message": "not configured"}
        if cfg.is_r2_configured():
            if quick:
                out["r2"] = {"ok": True, "message": "configured"}
            else:
                try:
                    rd = R2Client(cfg).diagnose()
                    out["r2"] = {
                        "ok": rd.ok,
                        "message": "reachable" if rd.ok else "unavailable",
                    }
                except Exception:  # noqa: BLE001 — status is informational
                    log.warning("status: r2 check failed", exc_info=True)
                    out["r2"] = {"ok": False, "message": "unavailable"}
        else:
            out["r2"] = {"ok": False, "message": "not configured"}
        out["semantic"] = _semantic_status(cfg, probe_provider=not quick)
    out["ok"] = bool(out["mongo"].get("ok") and out["r2"].get("ok"))
    return _ok(status=out)


def _semantic_status(cfg: Config, *, probe_provider: bool = True) -> Dict[str, Any]:
    """Provider health + embedding coverage; never raises (informational)."""
    try:
        configured = bool(cfg.is_embedding_configured())
    except Exception:  # noqa: BLE001 — status is informational
        configured = False
    sem: Dict[str, Any] = {
        "configured": configured,
        "model": (cfg.embedding_model or "") if configured else "",
        "total": 0,
        "current": 0,
        "missing": 0,
        "stale": 0,
        "effective_mode": "keyword",
        "message": "disabled (provider = none)" if not configured else "configured",
    }
    if configured:
        sem["effective_mode"] = "hybrid"
        if probe_provider:
            try:
                diag = diagnose_embedding(cfg)
                ok = bool(diag.get("ok"))
                sem["provider_ok"] = ok
                if ok:
                    sem["message"] = "ready"
                else:
                    sem["message"] = "provider unavailable — searches fall back to keyword"
                    sem["effective_mode"] = "keyword"
            except Exception:  # noqa: BLE001 — status is informational
                log.warning("status: embedding check failed", exc_info=True)
                sem["provider_ok"] = False
                sem["message"] = "provider unavailable — searches fall back to keyword"
                sem["effective_mode"] = "keyword"
        else:
            sem["message"] = "configured"
    try:
        counts = _store().embedding_status()
        for key in ("total", "current", "missing", "stale"):
            sem[key] = int(counts.get(key) or 0)
    except Exception:  # noqa: BLE001 — coverage stays 0 when Mongo is unavailable
        log.warning("status: embedding coverage unavailable", exc_info=True)
    return sem


@app.get("/api/memories/duplicates", tags=["memories"])
def find_duplicates(
    request: Request,
    threshold: float = Query(0.9, description="Cosine similarity threshold 0–1"),
    limit: int = Query(50, description="Max groups returned"),
) -> Dict[str, Any]:
    """Groups of near-duplicate active memories (needs an embedding provider)."""
    try:
        store = _store()
        identity = getattr(request.state, "auth", None)
        groups = store.duplicates(
            threshold=float(threshold),
            limit=int(limit),
            owner=_owner_filter(request),
            constraint=_token_constraint(identity),
            access=_access_context(request),
        )
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))
    return _ok(groups=groups, count=len(groups))


class MergeBody(BaseModel):
    keep_id: str
    merge_ids: List[str] = []


@app.post(
    "/api/memories/batch",
    tags=["memories"],
    summary="Batch-get memories by id",
)
def batch_get_memories(body: BatchGetBody, request: Request) -> Dict[str, Any]:
    """Fetch many memories in one request. Requires ``memory:read``. Max 50 ids."""
    ids = [i.strip() for i in (body.ids or []) if i and str(i).strip()]
    if not ids:
        return _bad_request("ids is required")
    # Preserve order, drop dupes.
    seen = set()
    ordered: List[str] = []
    for mid in ids:
        if mid in seen:
            continue
        seen.add(mid)
        ordered.append(mid)
    if len(ordered) > BATCH_MAX_IDS:
        return _bad_request(f"ids limit is {BATCH_MAX_IDS}")
    try:
        store = _store()
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    identity = getattr(request.state, "auth", None)
    memories: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for mid in ordered:
        try:
            doc = store.get(mid, include_content=True, access=_access_context(request))
            if not _can_touch(identity, doc):
                errors.append({"id": mid, "error": "forbidden"})
                continue
            memories.append(doc)
        except AccessDenied:
            errors.append({"id": mid, "error": "forbidden"})
        except NotFound:
            errors.append({"id": mid, "error": "not found"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": mid, "error": str(exc)})
    return _ok(memories=memories, errors=errors, count=len(memories))


@app.post("/api/memories/merge", tags=["memories"])
def merge_memories(body: MergeBody, request: Request) -> Dict[str, Any]:
    """Merge duplicates into keep_id: union tags + links, archive the rest.

    Requires ``memory:write``. A read-only token cannot archive via merge.
    """
    try:
        store = _store()
        identity = getattr(request.state, "auth", None)
        keep = store.get(
            body.keep_id, include_content=False, access=_access_context(request)
        )
        if not _can_touch(identity, keep):
            return _forbidden()
        safe_ids: List[str] = []
        for mid in body.merge_ids or []:
            if not mid or mid == body.keep_id:
                continue
            try:
                other = store.get(
                    mid, include_content=False, access=_access_context(request)
                )
            except (AccessDenied, NotFound):
                continue
            if _can_touch(identity, other):
                safe_ids.append(mid)
        res = store.merge(
            body.keep_id, safe_ids, owner=_owner_filter(request),
            access=_access_context(request),
        )
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except StoreError as exc:
        if "forbidden" in str(exc).lower():
            return _forbidden()
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))
    return _ok(**res)


@app.get("/api/memories/{memory_id}", tags=["memories"])
def get_memory(memory_id: str, request: Request) -> Dict[str, Any]:
    """Fetch a single memory (metadata + R2 content)."""
    try:
        store = _store()
        doc = store.get(
            memory_id, include_content=True, access=_access_context(request)
        )
        if not _can_touch(getattr(request.state, "auth", None), doc):
            return _forbidden()
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(memory=doc)


@app.get(
    "/api/memories/{memory_id}/download",
    tags=["memories"],
    summary="Download .md or presigned URL",
)
def download_memory(
    memory_id: str,
    request: Request,
    url: bool = Query(False, description="If true, return a presigned GET URL"),
) -> Dict[str, Any]:
    """Download full markdown from R2, or a time-limited presigned URL."""
    try:
        store = _store()
        doc = store.get(
            memory_id, include_content=False, access=_access_context(request)
        )
        if not _can_touch(getattr(request.state, "auth", None), doc):
            return _forbidden()
        result = store.download(
            memory_id, url=url, access=_access_context(request)
        )
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    return _ok(**result)


@app.delete("/api/memories/{memory_id}", tags=["memories"])
def delete_memory(memory_id: str, request: Request) -> Dict[str, Any]:
    """Delete a memory from MongoDB + R2."""
    try:
        store = _store()
        existing = store.get(
            memory_id, include_content=False, access=_access_context(request)
        )
        if not _can_touch(getattr(request.state, "auth", None), existing):
            return _forbidden()
        result = store.delete(memory_id, access=_access_context(request))
    except AccessDenied as exc:
        return _forbidden(str(exc))
    except NotFound as exc:
        return _err(f"Not found: {exc}")
    except ConfigError as exc:
        return _err(f"Not configured: {exc}")
    except (StoreError, NotFound) as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{_type(exc).__name__}: {exc}")
    _record_audit(
        request,
        action="memory.delete",
        resource_type="memory",
        resource_id=memory_id,
    )
    _fire_webhook("memory.deleted", {"id": memory_id})
    return _ok(deleted=result.get("deleted", True), id=memory_id)


@app.get("/api/skill-pack.zip", tags=["meta"], summary="Download skill pack zip")
def skill_pack_zip(request: Request) -> StreamingResponse:
    """ZIP with SKILL.md + .env.example for installing remote-memory in an LLM tool."""
    base = _request_base_url(request)
    prompt = build_skill_prompt(base)
    # build_skill_prompt already returns a complete SKILL.md with frontmatter.
    skill_md = prompt if prompt.lstrip().startswith("---") else (
        "---\n"
        "name: remote-memory\n"
        "description: >-\n"
        f"  Remote global memory via HTTPS at {base}.\n"
        "---\n\n"
        + prompt
    )
    env_example = (
        f"# Remote memory HTTP API + MCP\n"
        f"MEMORY_API_BASE={base}\n"
        f"MEMORY_API_TOKEN=mem_tok_REPLACE_ME\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("remote-memory/SKILL.md", skill_md)
        zf.writestr("remote-memory/.env.example", env_example)
        zf.writestr(
            "remote-memory/README.txt",
            "remote-memory skill pack\n"
            "======================\n\n"
            "Hosted HTTP API:\n"
            "  1. Copy remote-memory/SKILL.md into your tool's skills directory.\n"
            "  2. Admin UI → API Tokens → Create token (memory:read + memory:write).\n"
            "  3. Copy .env.example → .env and set MEMORY_API_TOKEN (shown once).\n"
            "  4. Test: curl -H \"Authorization: Bearer $MEMORY_API_TOKEN\" "
            f"{base}/api/memories?limit=3\n\n"
            "Remote HTTP MCP (same token):\n"
            f"  URL: {base}/api/mcp/\n"
            "  Header: Authorization: Bearer <token>\n"
            "  Methods: initialize, tools/list, tools/call\n\n"
            f"Guide (JSON): {base}/api/guide\n"
            f"Skill prompt: {base}/api/skill-prompt\n",
        )
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="remote-memory-skill-pack.zip"'
        },
    )


@app.post("/api/derive-endpoint")
def derive(body: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve an R2 endpoint from account id + explicit endpoint.

    Lets the form show a live 'Resolved endpoint' hint without duplicating
    the derivation logic in JS.
    """
    account_id = str(body.get("account_id") or "")
    endpoint = str(body.get("endpoint") or "")
    return _ok(endpoint=derive_endpoint(account_id, endpoint))


# ── Export / import (backup) ──────────────────────────────────────────────
@app.get("/api/export", tags=["meta"], summary="Export all memories (zip backup)")
def export_all() -> Response:
    """Download a zip backup: index.json + manifest.json + memories/<id>.md."""
    from .. import backup

    rid = uuid.uuid4().hex[:12]
    try:
        data = backup.export_bytes(Config.load(), store=_store())
    except ConfigError:
        observe_backup("export", "error")
        log.warning("export: not configured request_id=%s", rid)
        return JSONResponse(
            status_code=400,
            content=_err("Not configured", request_id=rid),
        )
    except backup.BackupError as exc:
        observe_backup("export", "error")
        log.error("export failed request_id=%s: %s", rid, exc)
        return JSONResponse(
            status_code=500,
            content=_err(f"Export failed: {exc}", request_id=rid),
        )
    except Exception:  # noqa: BLE001 — redacted 500 with a correlation ID
        observe_backup("export", "error")
        log.error("export crashed request_id=%s", rid, exc_info=True)
        return JSONResponse(
            status_code=500,
            content=_err("Export failed", request_id=rid),
        )
    observe_backup("export", "ok")
    filename = f"memory-export-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.zip"
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/import", tags=["meta"], summary="Import memories from a zip (admin)")
async def import_all(request: Request) -> Any:
    """Restore memories from an export zip (send the raw zip bytes as the body)."""
    from .. import backup

    rid = uuid.uuid4().hex[:12]
    limit = backup.MAX_ARCHIVE_BYTES
    declared = request.headers.get("content-length")
    if declared:
        try:
            declared_n = int(declared)
        except ValueError:
            observe_backup("import", "error")
            return JSONResponse(
                status_code=400,
                content=_err("invalid Content-Length", request_id=rid),
            )
        if declared_n > limit:
            observe_backup("import", "error")
            return JSONResponse(
                status_code=413,
                content=_err("import body too large", request_id=rid),
            )

    spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    total = 0
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            total += len(chunk)
            if total > limit:
                observe_backup("import", "error")
                return JSONResponse(
                    status_code=413,
                    content=_err("import body too large", request_id=rid),
                )
            spool.write(chunk)
        if total == 0:
            observe_backup("import", "error")
            return JSONResponse(
                status_code=400,
                content=_err("empty body — send the zip bytes", request_id=rid),
            )
        spool.seek(0)
        try:
            res = backup.import_bytes(
                Config.load(), spool, store=_store(), strict=True
            )
        except ConfigError:
            observe_backup("import", "error")
            log.warning("import: not configured request_id=%s", rid)
            return JSONResponse(
                status_code=400,
                content=_err("Not configured", request_id=rid),
            )
        except backup.BackupError as exc:
            observe_backup("import", "error")
            log.warning("import rejected request_id=%s: %s", rid, exc)
            return JSONResponse(
                status_code=400,
                content=_err(f"Import rejected: {exc}", request_id=rid),
            )
        except Exception:  # noqa: BLE001 — redacted 500 with a correlation ID
            observe_backup("import", "error")
            log.error("import crashed request_id=%s", rid, exc_info=True)
            return JSONResponse(
                status_code=500,
                content=_err("Import failed", request_id=rid),
            )
    finally:
        spool.close()
    if res["count"]:
        _record_audit(
            request, action="memory.import", resource_type="memory", details={"count": res["count"]}
        )
        _fire_webhook("memory.imported", {"count": res["count"]})
    observe_backup("import", "ok")
    return _ok(**res)


# ── SPA root ──────────────────────────────────────────────────────────────
# Assets whose change should invalidate the browser cache of index.html's
# <link>/<script> URLs. The version is computed from their size+mtime so UI
# deploys take effect without a manual `?v=` bump.
_ASSET_FILES = (
    "styles.css",
    "redesign.css",
    "reading-room.css",
    "app.js",
    "sw.js",
    "manifest.webmanifest",
)


def _asset_version() -> str:
    h = hashlib.sha1()
    for name in _ASSET_FILES:
        try:
            st = (STATIC_DIR / name).stat()
            h.update(f"{name}:{st.st_size}:{int(st.st_mtime)}".encode())
        except OSError:
            h.update(f"{name}:missing".encode())
    return h.hexdigest()[:10]


@app.get("/sw.js", include_in_schema=False)
def service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/")
def index() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"\?v=[A-Za-z0-9._-]+", f"?v={_asset_version()}", html)
    return HTMLResponse(html, headers={
        "Cache-Control": "no-cache, must-revalidate",
        "Content-Security-Policy": (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "base-uri 'none'; "
            "form-action 'self'; "
            "frame-ancestors 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "same-origin",
    })


@app.get("/sample")
def sample_design() -> RedirectResponse:
    """Redirect to the static mockup so relative CSS/JS paths resolve under /static/."""
    return RedirectResponse(url="/static/sample-design.html", status_code=302)


@app.get("/sample/capture")
def sample_capture() -> RedirectResponse:
    """Chat-style capture UI mock (Telegram / quick-capture direction)."""
    return RedirectResponse(url="/static/sample-capture.html", status_code=302)


@app.get("/sample/landing")
def sample_landing() -> RedirectResponse:
    """Public landing page mock (logged-out front-porch direction)."""
    return RedirectResponse(url="/static/sample-landing.html", status_code=302)


@app.get("/sample/register")
def sample_register() -> RedirectResponse:
    """Access-register mock (unified people + keys direction)."""
    return RedirectResponse(url="/static/sample-access-register.html", status_code=302)


@app.exception_handler(StoreUnavailable)
def store_unavailable_handler(_request, _exc):  # type: ignore[no-untyped-def]
    return JSONResponse(
        status_code=503,
        content=_err("MongoDB is not configured", code="mongo_unavailable"),
    )


@app.exception_handler(404)
def not_found_handler(_request, _exc):  # type: ignore[no-untyped-def]
    # Single-page app: unknown non-/api routes fall back to index.html so deep
    # links work. (API routes are not under this handler's typical paths.)
    return JSONResponse(status_code=404, content=_err("Not found"))
