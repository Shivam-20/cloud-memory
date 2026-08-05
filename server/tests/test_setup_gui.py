# ruff: noqa: EXE002
"""Tests for the setup GUI: pure helpers + a display-guarded smoke test.

The GUI widgets themselves need a display; every pure helper is tested
headlessly here, and the smoke test skips when no DISPLAY/WAYLAND_DISPLAY
is available (e.g. bare CI). Run with `xvfb-run -a pytest tests/test_setup_gui.py`
to include the smoke test.
"""

from __future__ import annotations

import os

import pytest

tk = pytest.importorskip("tkinter")

from memory_mcp.config import Config
from memory_mcp.setup_gui import (
    clamp_limit,
    coerce_ttl,
    completeness_text,
    derive_endpoint,
    gui_prefs_path,
    load_prefs,
    save_prefs,
    validate_ttl,
)

HAS_DISPLAY = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# ── Pure helpers ─────────────────────────────────────────────────────────
def test_derive_endpoint_from_account_id() -> None:
    assert derive_endpoint("acct123", "") == "https://acct123.r2.cloudflarestorage.com"


def test_derive_endpoint_explicit_wins() -> None:
    assert (
        derive_endpoint("acct123", "https://custom.example.com/")
        == "https://custom.example.com"
    )


def test_derive_endpoint_empty() -> None:
    assert derive_endpoint("", "") == ""
    assert derive_endpoint("   ", None) == ""


def test_validate_ttl() -> None:
    assert validate_ttl("3600") is True
    assert validate_ttl("0") is True
    assert validate_ttl("") is True
    assert validate_ttl("  ") is True
    assert validate_ttl("-5") is False
    assert validate_ttl("abc") is False


def test_coerce_ttl() -> None:
    assert coerce_ttl("3600") == 3600
    assert coerce_ttl("") == 3600
    assert coerce_ttl("nope") == 3600
    assert coerce_ttl(None) == 3600


def test_clamp_limit() -> None:
    assert clamp_limit("50") == 50
    assert clamp_limit("1000") == 200
    assert clamp_limit("1") == 5
    assert clamp_limit("junk") == 102


def test_completeness_text_full() -> None:
    cfg = Config(
        mongodb_uri="mongodb://x",
        r2_account_id="a",
        r2_access_key_id="k",
        r2_secret_access_key="s",
    )
    assert "MongoDB ✓" in completeness_text(cfg)
    assert "R2 ✓" in completeness_text(cfg)


def test_completeness_text_missing_names_fields() -> None:
    cfg = Config(mongodb_uri="mongodb://x", r2_account_id="a")
    text = completeness_text(cfg)
    assert "MongoDB ✓" in text
    assert "R2 ✗" in text
    assert "access key id" in text
    assert "secret access key" in text


def test_completeness_text_none() -> None:
    assert (
        completeness_text(Config())
        == "MongoDB ✗ (uri)   R2 ✗ (account id, access key id, secret access key)"
    )


# ── GUI prefs ────────────────────────────────────────────────────────────
def test_prefs_roundtrip(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    save_prefs({"theme": "dark", "geometry": "900x600+1+2"})
    assert load_prefs() == {"theme": "dark", "geometry": "900x600+1+2"}
    assert gui_prefs_path() == tmp_path / "gui.json"


def test_load_prefs_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    assert load_prefs() == {}


def test_load_prefs_corrupt(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    (tmp_path / "gui.json").write_text("{not json", encoding="utf-8")
    assert load_prefs() == {}


# ── Widget smoke test ────────────────────────────────────────────────────
@pytest.mark.skipif(not HAS_DISPLAY, reason="no display available")
def test_window_opens_with_three_tabs() -> None:
    from memory_mcp.setup_gui import SetupWindow

    app = SetupWindow(cfg=Config(mongodb_uri="mongodb://test"))
    try:
        app.update_idletasks()
        tabs = [app._notebook.tab(t, "text") for t in app._notebook.tabs()]
        assert tabs == ["Credentials", "Config", "Memories"]
    finally:
        app.destroy()
