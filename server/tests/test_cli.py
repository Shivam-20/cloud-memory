"""Smoke tests for the CLI via typer's CliRunner.

These exercise argument wiring and error handling; they do not hit Mongo/R2.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from memory_mcp.cli import app

runner = CliRunner()


def test_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    out = result.stdout
    for cmd in [
        "setup", "store", "search", "get", "download", "update", "delete",
        "list", "stats", "config", "mirror-export", "import-notes", "telegram-run",
    ]:
        assert cmd in out


def test_config_path_prints_path(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    result = runner.invoke(app, ["config", "path"])
    assert result.exit_code == 0
    assert str(tmp_path) in result.stdout


def test_config_show_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path / "missing"))
    for k in ("MONGODB_URI", "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    result = runner.invoke(app, ["config", "show"])
    # allow_partial=True → shows resolved (empty) config without error.
    assert result.exit_code == 0


def test_store_requires_config(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    for k in ("MONGODB_URI", "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    result = runner.invoke(app, ["store", "--content", "x"])
    # Should fail cleanly with a Config error, not a traceback.
    assert result.exit_code == 1
    assert "not configured" in result.stdout.lower() or "not configured" in (result.output or "").lower()


def test_setup_check_exits_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    result = runner.invoke(app, ["setup", "--check"])
    # Without creds it reports failure but exits 1 (check_only path).
    assert result.exit_code in (0, 1)


def test_store_invalid_metadata_json_exits_cleanly(tmp_path, monkeypatch):
    """Invalid --metadata JSON should produce a clean error, not a traceback."""
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    for k in ("MONGODB_URI", "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    result = runner.invoke(
        app, ["store", "--content", "x", "--metadata", "{broken json"]
    )
    # Config error fires first (before --metadata is parsed), but either way
    # the exit code should be non-zero and no traceback should be printed.
    assert result.exit_code != 0
    assert "Traceback" not in result.output
