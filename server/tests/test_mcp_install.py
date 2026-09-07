"""Tests for the memory MCP server installer (mcp_install).

These write into a temp HOME so real tool configs are never touched. The
claude/codex CLI paths are neutralised (shutil.which -> None) so only the
JSON/TOML writers run.
"""

from __future__ import annotations

import json

import pytest

from memory_mcp import mcp_install


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Redirect HOME to a temp dir and disable CLI-based tool registration."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(mcp_install.shutil, "which", lambda _x: None)
    yield


def test_install_writes_cursor_mcp_json(tmp_path) -> None:
    (tmp_path / ".cursor").mkdir()
    installed = mcp_install.install_all()
    assert "cursor" in installed
    data = json.loads((tmp_path / ".cursor" / "mcp.json").read_text())
    assert "memory" in data["mcpServers"]
    entry = data["mcpServers"]["memory"]
    assert entry["args"] == ["-m", "memory_mcp.server"]
    assert "command" in entry


def test_install_writes_codex_toml(tmp_path) -> None:
    (tmp_path / ".codex").mkdir()
    mcp_install.install_all()
    cfg = (tmp_path / ".codex" / "config.toml").read_text()
    assert "[mcp_servers.memory]" in cfg
    assert "memory_mcp.server" in cfg


def test_install_writes_continue_array(tmp_path) -> None:
    (tmp_path / ".continue").mkdir()
    mcp_install.install_all()
    data = json.loads((tmp_path / ".continue" / "config.json").read_text())
    servers = data["experimental"]["modelContextProtocolServers"]
    assert len(servers) == 1
    assert servers[0]["transport"]["args"] == ["-m", "memory_mcp.server"]


def test_install_writes_zcode_servers(tmp_path) -> None:
    (tmp_path / ".zcode").mkdir()
    mcp_install.install_all()
    data = json.loads((tmp_path / ".zcode" / "cli" / "config.json").read_text())
    assert "memory" in data["mcp"]["servers"]
    assert data["mcp"]["servers"]["memory"]["enabled"] is True


def test_install_is_idempotent(tmp_path) -> None:
    (tmp_path / ".cursor").mkdir()
    assert "cursor" in mcp_install.install_all()
    # Second run must not re-add / duplicate.
    assert "cursor" not in mcp_install.install_all()
    data = json.loads((tmp_path / ".cursor" / "mcp.json").read_text())
    assert list(data["mcpServers"].keys()) == ["memory"]


def test_uninstall_removes(tmp_path) -> None:
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".continue").mkdir()
    mcp_install.install_all()
    removed = mcp_install.uninstall_all()
    assert "cursor" in removed and "continue" in removed
    assert "memory" not in json.loads((tmp_path / ".cursor" / "mcp.json").read_text()).get("mcpServers", {})
    servers = json.loads((tmp_path / ".continue" / "config.json").read_text())["experimental"]["modelContextProtocolServers"]
    assert servers == []


def test_status_reports_registration(tmp_path) -> None:
    (tmp_path / ".cursor").mkdir()
    mcp_install.install_all()
    rows = {r["id"]: r for r in mcp_install.status_all()}
    assert rows["cursor"]["detected"] is True
    assert rows["cursor"]["registered"] is True
    assert rows["codex"]["registered"] is False


def test_cli_mcp_subcommand_smoke(tmp_path) -> None:
    from typer.testing import CliRunner

    from memory_mcp.cli import app

    runner = CliRunner()
    r = runner.invoke(app, ["mcp", "list-tools"])
    assert r.exit_code == 0
    assert "Claude Code" in r.output and "Cursor" in r.output

    r2 = runner.invoke(app, ["mcp", "status"])
    assert r2.exit_code == 0
    assert "Detected" in r2.output and "Registered" in r2.output
