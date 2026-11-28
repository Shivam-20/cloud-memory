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

