"""Public-origin helpers shared by the web app, auth middleware and OAuth AS.

Keeping one implementation matters: the OAuth issuer, the 401 challenge's
``resource_metadata`` and the access-token audience must all derive from the
same origin, even behind a trusted reverse proxy.
"""

from __future__ import annotations

import os
from typing import Any


def trust_proxy() -> bool:
    return (os.environ.get("MEMORY_TRUST_PROXY") or "").strip().lower() in {"1", "true", "yes"}


def public_base_url(request: Any) -> str:
    """Public base URL for this request, honouring forwarded headers only when trusted."""
    forced = (os.environ.get("MEMORY_PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if forced:
        return forced
    proto = request.url.scheme
    host = request.headers.get("host")
    if trust_proxy():
        proto = request.headers.get("x-forwarded-proto") or proto
        host = request.headers.get("x-forwarded-host") or host
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def mcp_resource(request: Any) -> str:
    """Canonical MCP resource identifier (no trailing slash)."""
    return public_base_url(request).rstrip("/") + "/api/mcp"
