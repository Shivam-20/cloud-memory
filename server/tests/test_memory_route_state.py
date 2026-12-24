"""Phase 6 — Memories route state safety.

Runs the Node behaviour tests for the pure route-state helper and asserts
the static wiring contracts (script order, cache-busting, valid row markup).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "memory_mcp" / "web" / "static"
JS_TEST = Path(__file__).resolve().parent / "js" / "memory_route_state.test.mjs"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_route_state_node_behaviour() -> None:
    proc = subprocess.run(
        ["node", "--test", str(JS_TEST)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_route_state_script_loads_before_app_js() -> None:
    html = _read("index.html")
    helper = html.index('src="/static/memory-route-state.js?v=')
    app = html.index('src="/static/app.js?v=')
    assert helper < app
    assert 'memory-route-state.js?v=' in html and html.count("defer></script>") >= 2


def test_route_state_is_cache_busted() -> None:
    from memory_mcp.web import app as app_mod

    assert "memory-route-state.js" in app_mod._ASSET_FILES


def test_app_uses_single_route_serializer() -> None:
    js = _read("app.js")
    assert "window.MemoryRouteState" in js
    assert "RouteState.toApiParams(state)" in js
    assert "RouteState.contextKey(state)" in js
    assert "RouteState.toHash(readMemState(), selectedMemoryId)" in js
    # Repeated keys (tags=a&tags=b) must never be flattened for routing.
    assert "Object.fromEntries(new URLSearchParams" not in js
    assert "applyMemParams" not in js


def test_memory_rows_have_no_nested_interactive_controls() -> None:
    js = _read("app.js")
    html = _read("index.html")
    assert 'document.createElement(useMemv ? "button"' not in js
    assert 'wrap.setAttribute("role", "listitem")' in js
    assert 'wrap.setAttribute("role", "option")' not in js
    assert 'class="memv-row-open mem-row-open"' in js
    assert 'id="mem-list" class="mem-list" role="list"' in html
    assert 'role="listbox"' not in html.split('id="mem-list"', 1)[1].split(">", 1)[0]
    assert "#tab-memories .memv-row-open" in _read("reading-room.css")


def test_memories_list_with_side_panel() -> None:
    html, js = _read("index.html"), _read("app.js")
    page = html.split('id="tab-memories"', 1)[1].split('id="tab-tokens"', 1)[0]
    # Graph, duplicates and tags live in the page's More menu.
    menu = page.split('id="mem-more"', 1)[1].split("</details>", 1)[0]
    for control in ('data-view="graph"', 'id="mem-dupes-btn"', 'id="mem-tags-btn"'):
        assert control in menu
    # The reader is a labelled dialog outside the part that becomes inert.
    chrome, panel = page.split('id="mem-bulk-bar"', 1)
    assert 'id="mem-chrome"' in chrome and 'id="mem-detail-wrap"' not in chrome
    assert 'role="dialog" aria-modal="true" aria-labelledby="mem-detail-title"' in panel
    # Every id the script looks up on this page exists exactly once.
    for name in ("mem-workspace", "mem-agent", "mem-days", "mem-scope", "mem-mode", "mem-clear",
                 "mem-history", "mem-priority", "mem-meta-toggle", "mem-raw-toggle", "mem-delete",
                 "mem-link-add", "mem-inline-save", "mem-bulk-archive", "mem-library", "mem-org-bulkbar"):
        assert html.count(f'id="{name}"') == 1, name
    assert 'searching ? "Best matches" : memoryDayLabel(r.created_at)' in js
