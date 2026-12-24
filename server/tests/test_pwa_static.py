"""Source contracts for the role-aware UI and private PWA cache clearing.

These assert the shipped static assets rather than a browser runtime; the
end-to-end check (viewer sees no admin tabs, cache stays empty after logout)
is manual, as the plan requires.
"""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "memory_mcp" / "web" / "static"


def _app_js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _sw_js() -> str:
    return (STATIC / "sw.js").read_text(encoding="utf-8")


def test_auth_tracks_role_from_me() -> None:
    js = _app_js()
    assert 'let AUTH = { auth_enabled: true, authenticated: false, username: null, role: null, kind: "admin" };' in js
    assert "role: data.role" in js


def test_non_admin_roles_hide_admin_tabs() -> None:
    js = _app_js()
    assert "function isAdminSession(" in js
    assert 'AUTH.role !== "admin"' in js or 'AUTH.role === "admin"' in js
    # The restriction is driven by the session helper, not only by token kind.
    assert "isAdminSession()" in js


def test_logout_clears_private_caches() -> None:
    js = _app_js()
    assert "CLEAR_PRIVATE_CACHE" in js
    assert 'startsWith("memory-data-")' in js
    assert "caches.delete" in js


def test_service_worker_deletes_data_caches_on_message() -> None:
    sw = _sw_js()
    assert 'addEventListener("message"' in sw
    assert "CLEAR_PRIVATE_CACHE" in sw
    assert 'startsWith("memory-data-")' in sw
    assert "caches.delete" in sw


def test_all_private_api_routes_bypass_service_worker_cache():
    sw = _sw_js()
    private = sw.index('if (url.pathname.startsWith("/api/")) return;')
    assert private < sw.index('event.respondWith(')
    assert 'caches.open(DATA)' not in sw
    assert 'k !== SHELL && k !== DATA' not in sw
