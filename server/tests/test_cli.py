"""Smoke tests for the CLI via typer's CliRunner.

These exercise argument wiring and error handling; they do not hit Mongo/R2.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from memory_mcp.cli import app

runner = CliRunner()


def _plain_help(result) -> str:
    """Help text independent of Rich wrapping on an 80-col CI pty."""
    raw = f"{result.stdout or ''}{result.output or ''}"
    plain = re.sub(r"\x1b\[[0-9;]*m", "", raw)
    return plain.replace("-\n", "-").replace("\n", " ")


def test_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    out = result.stdout
    assert "MEMORY_ORG_API=1" in out
    for cmd in [
        "setup", "store", "search", "get", "download", "update", "delete",
        "list", "stats", "config", "mirror-export", "import-notes", "telegram-run",
        "migrate-organization", "bulk", "workspaces", "workspace-create", "workspace-show",
        "workspace-edit", "workspace-archive", "workspace-unarchive", "workspace-remove",
        "tag-create", "tag-edit", "tag-merge", "tag-archive", "tag-detach", "views",
        "view-create", "view-update", "view-delete",
    ]:
        assert cmd in out
    search_help = runner.invoke(app, ["search", "--help"])
    assert search_help.exit_code == 0
    assert "__unassigned__" in search_help.stdout
    assert "any" in search_help.stdout and "all" in search_help.stdout


def test_organization_migration_cli_documents_reviewed_hash_flow(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setenv("NO_COLOR", "1")
    command = get_command(app).get_command(None, "migrate-organization")
    flags = {opt for param in command.params for opt in (param.opts or [])}
    for option in ("--dry-run", "--apply", "--plan-hash", "--resume", "--verify", "--mapping"):
        assert option in flags
    result = runner.invoke(app, ["migrate-organization", "--help"])
    assert result.exit_code == 0
    help_text = _plain_help(result)
    for option in ("--dry-run", "--apply", "--plan-hash", "--resume", "--verify", "--mapping"):
        assert option in help_text


def test_cli_workspace_and_tag_match_options_pass_through(monkeypatch):
    from memory_mcp import cli

    calls = {}

    class FakeStore:
        def search(self, query, **kwargs):
            calls["search"] = (query, kwargs)
            return []

        def list(self, **kwargs):
            calls["list"] = kwargs
            return []

        def store(self, **kwargs):
            calls["store"] = kwargs
            return {"id": "created"}

        def update(self, memory_id, **kwargs):
            calls["update"] = (memory_id, kwargs)
            return {"id": memory_id}

        def bulk_edit(self, memory_ids, **kwargs):
            calls["bulk"] = (memory_ids, kwargs)
            return {"count": len(memory_ids), "errors": []}

    monkeypatch.setattr(cli, "_store", lambda: FakeStore())
    monkeypatch.setattr(cli, "_auto_project", lambda: "cwd-workspace")
    search_result = runner.invoke(app, ["search", "meaning", "--workspace", "alpha", "--tag", "one", "--tag", "two", "--tag-match", "all", "--json"])
    assert search_result.exit_code == 0, search_result.output
    assert calls["search"][1]["workspace"] == "alpha"
    assert calls["search"][1]["tag_match"] == "all"
    list_result = runner.invoke(app, ["list", "--workspace", "__unassigned__", "--tag-match", "any", "--json"])
    assert list_result.exit_code == 0, list_result.output
    assert calls["list"]["workspace"] == "__unassigned__"
    assert calls["list"]["tag_match"] == "any"
    store_result = runner.invoke(app, ["store", "--content", "body", "--workspace", "alpha"])
    assert store_result.exit_code == 0, store_result.output
    assert calls["store"]["workspace"] == "alpha"
    assert calls["store"]["project"] is None
    update_result = runner.invoke(app, ["update", "id-1", "--workspace", "alpha"])
    assert update_result.exit_code == 0, update_result.output
    assert calls["update"][1]["workspace"] == "alpha"
    bulk_result = runner.invoke(app, ["bulk", "id-1", "id-2", "--workspace", "alpha", "--add-tag", "one", "--yes"])
    assert bulk_result.exit_code == 0, bulk_result.output
    assert calls["bulk"][1]["workspace"] == "alpha"


def test_organization_cli_crud_uses_shared_service(store, tmp_path, monkeypatch):
    from memory_mcp import cli, organization

    memory_store, _fake_r2 = store
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_ORG_API", "1")
    monkeypatch.setenv("MEMORY_ORG_DUAL_WRITE", "1")
    organization.ensure_organization_indexes(memory_store._db, memory_store._cfg.memory_collection)
    monkeypatch.setattr(cli, "_store", lambda: memory_store)

    created = runner.invoke(app, ["workspace-create", "alpha", "--name", "Alpha"])
    assert created.exit_code == 0, created.output
    edited = runner.invoke(app, ["workspace-edit", "alpha", "--description", "Team"])
    assert edited.exit_code == 0, edited.output
    assert '"description": "Team"' in edited.output
    assert runner.invoke(app, ["workspace-archive", "alpha", "--yes"]).exit_code == 0
    assert runner.invoke(app, ["workspace-unarchive", "alpha"]).exit_code == 0
    assert runner.invoke(app, ["workspace-create", "target", "--name", "Target"]).exit_code == 0
    memory = memory_store.store(content="move through CLI", workspace="alpha")
    dry_remove = runner.invoke(app, ["workspace-remove", "alpha", "--action", "reassign", "--target", "target", "--dry-run", "--key", "cli-reassign", "--batch-size", "1"])
    assert dry_remove.exit_code == 0, dry_remove.output
    remove = runner.invoke(app, ["workspace-remove", "alpha", "--action", "reassign", "--target", "target", "--key", "cli-reassign", "--batch-size", "1", "--yes"])
    assert remove.exit_code == 0, remove.output
    assert memory_store.get(memory["id"], include_content=False)["workspace_slug"] == "target"

    tag = runner.invoke(app, ["tag-create", "Planning"])
    assert tag.exit_code == 0, tag.output
    assert runner.invoke(app, ["tag-create", "Old"]).exit_code == 0
    assert runner.invoke(app, ["tag-create", "New"]).exit_code == 0
    legacy_rename = runner.invoke(app, ["tag-rename", "old", "new", "--yes"])
    assert legacy_rename.exit_code == 0, legacy_rename.output
    assert "deprecated alias" in legacy_rename.output.lower()
    assert runner.invoke(app, ["tag-create", "Temporary"]).exit_code == 0
    legacy_delete = runner.invoke(app, ["tag-delete", "temporary", "--yes"])
    assert legacy_delete.exit_code == 0, legacy_delete.output
    assert "deprecated alias" in legacy_delete.output.lower()
    view = runner.invoke(app, ["view-create", "All planning", "--filters", '{"tags":["planning"],"tag_match":"all"}'])
    assert view.exit_code == 0, view.output
    view_id = json.loads(view.output)["id"]
    assert runner.invoke(app, ["views"]).exit_code == 0
    assert runner.invoke(app, ["view-delete", view_id, "--yes"]).exit_code == 0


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
