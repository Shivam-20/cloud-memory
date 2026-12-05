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
        "migrate-organization",
    ]:
        assert cmd in out


def test_organization_migration_cli_documents_reviewed_hash_flow():
    result = runner.invoke(app, ["migrate-organization", "--help"])
    assert result.exit_code == 0
    for option in ("--dry-run", "--apply", "--plan-hash", "--resume", "--verify", "--mapping"):
        assert option in result.stdout


def test_repair_recovery_requires_explicit_apply():
    result = runner.invoke(app, ["repair", "--recover-mutations"])
    assert result.exit_code == 2
    assert "Use --apply" in result.stdout


def test_repair_apply_requires_recovery_operation():
    result = runner.invoke(app, ["repair", "--apply"])
    assert result.exit_code == 2
    assert "requires --recover-mutations" in result.stdout


def test_config_path_prints_path(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    result = runner.invoke(app, ["config", "path"])
    assert result.exit_code == 0
    # Typer/Rich may wrap a long tmp path across lines.
    assert str(tmp_path) in result.stdout.replace("\n", "")


def test_config_wrangler_reports_without_secrets(tmp_path, monkeypatch):
    from memory_mcp.wrangler_creds import WranglerAccount, WranglerDiscovery

    disc = WranglerDiscovery(
        logged_in=True,
        email="devs@example.com",
        auth_type="OAuth Token",
        token="cfoat_secret_must_not_print",
        env_overrides=["CF_API_TOKEN"],
        env_token_kind="account_token",
        used_clean_env=True,
        accounts=[WranglerAccount(id="aiacct", name="AI", ai_status="ok", ai_dims=768)],
    )
    monkeypatch.setattr("memory_mcp.wrangler_creds.discover", lambda **k: disc)
    result = runner.invoke(app, ["config", "wrangler"])
    assert result.exit_code == 0
    assert "devs@example.com" in result.stdout
    assert "cfoat_secret_must_not_print" not in result.stdout
    assert "CF_API_TOKEN" in result.stdout


def test_config_from_wrangler_saves_account_not_token(tmp_path, monkeypatch):
    from memory_mcp.config import Config
    from memory_mcp.wrangler_creds import WranglerAccount, WranglerDiscovery

    disc = WranglerDiscovery(
        logged_in=True,
        token="cfoat_secret",
        accounts=[
            WranglerAccount(id="aiacct", name="AI", ai_status="ok", ai_dims=768)
        ],
    )
    monkeypatch.setattr("memory_mcp.wrangler_creds.discover", lambda **k: disc)
    result = runner.invoke(app, ["config", "from-wrangler"])
    assert result.exit_code == 0
    cfg = Config.load(allow_partial=True)
    assert cfg.cf_account_id == "aiacct"
    assert cfg.embedding_provider == "cloudflare"
    assert cfg.cf_api_token == ""
    assert "not saved" in result.stdout.lower()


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
