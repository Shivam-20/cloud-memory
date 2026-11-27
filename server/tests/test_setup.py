"""Tests for the setup wizard connection checks (no real Mongo/R2).

Patches MemoryStore.ping and R2Client to deterministic results.
"""

from __future__ import annotations

import pytest
from rich.console import Console

from memory_mcp import setup_wizard as wiz
from memory_mcp.config import Config


def test_check_only_reports_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config()  # completely empty
    code = wiz.run_setup(check_only=True, cfg=cfg)
    assert code == 1


def test_check_only_all_pass(monkeypatch):
    cfg = Config(
        mongodb_uri="mongodb://x/y",
        mongodb_db="db", memory_collection="mem",
        r2_account_id="a", r2_access_key_id="k", r2_secret_access_key="s",
        r2_bucket="b", r2_endpoint="https://a.r2.cloudflarestorage.com",
    )
    # Patch the check helpers to pass.
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_roundtrip", lambda c, con: True)
    code = wiz.run_setup(check_only=True, cfg=cfg)
    assert code == 0


def test_save_and_check_writes_file(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb://x/y", mongodb_db="db", memory_collection="mem",
        r2_account_id="a", r2_access_key_id="k", r2_secret_access_key="s",
        r2_bucket="b", r2_endpoint="https://a.r2.cloudflarestorage.com",
    )
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_roundtrip", lambda c, con: True)
    code = wiz._save_and_check(cfg, force=False, c=Console(quiet=True))
    assert code == 0
    # config_path() == tmp_path/config.toml when MEMORY_CONFIG_DIR=tmp_path
    path = tmp_path / "config.toml"
    assert path.exists()


def test_save_and_check_registers_mcp_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb://x/y", mongodb_db="db", memory_collection="mem",
        r2_account_id="a", r2_access_key_id="k", r2_secret_access_key="s",
        r2_bucket="b", r2_endpoint="https://a.r2.cloudflarestorage.com",
    )
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_roundtrip", lambda c, con: True)
    calls = []
    monkeypatch.setattr(wiz.mcp_install, "install_all", lambda **kw: calls.append(kw) or ["claude"])
    code = wiz._save_and_check(cfg, force=False, c=Console(quiet=True), mcp=True)
    assert code == 0
    assert calls == [{}]


def test_save_and_check_no_mcp_skips_registration(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb://x/y", mongodb_db="db", memory_collection="mem",
        r2_account_id="a", r2_access_key_id="k", r2_secret_access_key="s",
        r2_bucket="b", r2_endpoint="https://a.r2.cloudflarestorage.com",
    )
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_roundtrip", lambda c, con: True)
    calls = []
    monkeypatch.setattr(wiz.mcp_install, "install_all", lambda **kw: calls.append(kw))
    code = wiz._save_and_check(cfg, force=False, c=Console(quiet=True), mcp=False)
    assert code == 0
    assert calls == []
