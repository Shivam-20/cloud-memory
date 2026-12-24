"""Source contracts for UI security: sanitized markdown rendering + CSP headers.

These assert the shipped static assets rather than a browser runtime; the
end-to-end CSP check is manual, as the plan requires.
"""

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "memory_mcp" / "web" / "static"


def _app_js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _index() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _oauth() -> str:
    return Path(__file__).resolve().parents[1] / "memory_mcp" / "web" / "oauth.py"


def test_sanitize_html_exists_in_app_js() -> None:
    js = _app_js()
    assert "function sanitizeHtml(" in js


def test_render_markdown_returns_sanitize_html() -> None:
    js = _app_js()
    assert "return sanitizeHtml(text)" in js
    assert "blockquote" in js
    assert '"a"' in js or "'a'" in js or "<a" in js


def test_index_has_no_inline_script_without_src() -> None:
    html = _index()
    # strip script tags with src= first; remaining <script ... > blocks are inline
    inline_scripts = re.findall(r"<script\b[^>]*>", html)
    for tag in inline_scripts:
        assert "src=" in tag, f"inline <script> without src: {tag!r}"


def test_oauth_escapes_interpolations() -> None:
    oauth = Path(_oauth()).read_text(encoding="utf-8")
    # every f-string or % / .format interpolation inside an HTML template should escape
    # Look for escapeHtml usage in oauth.py
    assert "escapeHtml" in oauth or "html.escape" in oauth


def test_csp_headers_in_app_py() -> None:
    app_py = Path(__file__).resolve().parents[1] / "memory_mcp" / "web" / "app.py"
    src = app_py.read_text(encoding="utf-8")
    assert "Content-Security-Policy" in src
    assert "script-src 'self'" in src
    assert "style-src 'self' 'unsafe-inline'" in src
    assert "img-src 'self' data:" in src
    assert "connect-src 'self'" in src
    assert "base-uri 'none'" in src
    assert "frame-ancestors 'none'" in src
    assert "X-Content-Type-Options" in src
    assert 'nosniff' in src



# ── Open-mode bind guard (raw uvicorn backstop) ──────────────────────────
def test_open_mode_rejects_remote_client(monkeypatch) -> None:
    """No MEMORY_ADMIN_PASSWORD + a non-loopback client → 403 everywhere.

    run.py refuses public binds, but a raw ``uvicorn memory_mcp.web.app:app
    --host 0.0.0.0`` bypasses that; the middleware is the backstop.
    """
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod

    monkeypatch.delenv("MEMORY_ADMIN_PASSWORD", raising=False)
    remote = TestClient(app_mod.app, client=("203.0.113.5", 1000))
    assert remote.get("/api/health").status_code == 403
    assert remote.get("/").status_code == 403
    body = remote.get("/api/health").json()
    assert "MEMORY_ADMIN_PASSWORD" in body["error"]


def test_open_mode_allows_loopback_client(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod

    monkeypatch.delenv("MEMORY_ADMIN_PASSWORD", raising=False)
    local = TestClient(app_mod.app, client=("127.0.0.1", 1000))
    assert local.get("/api/health").status_code == 200


def test_password_set_gives_remote_normal_auth(monkeypatch) -> None:
    """With a password set, a remote client gets the normal 401, not the guard 403."""
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod

    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "pw")
    remote = TestClient(app_mod.app, client=("203.0.113.5", 1000))
    assert remote.get("/api/memories").status_code == 401


def test_landing_section_has_no_inline_script() -> None:
    """The production landing must satisfy script-src 'self' — no inline JS."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    start = html.index('id="landing"')
    end = html.index('<main class="content"', start)
    section = html[start:end]
    assert "<script" not in section
    assert " onclick=" not in section
    assert "javascript:" not in section
