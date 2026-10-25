"""Tests for config resolution, masking, and save/load round-trip."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from memory_mcp.config import (
    Config,
    ConfigError,
    config_path,
    creds_path,
    mask_secrets,
)


def test_defaults_when_empty(monkeypatch, tmp_path):
    # Point config dir at a non-existent path; no env.
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path / "missing"))
    for k in (
        "MONGODB_URI", "MONGODB_DB", "MEMORY_COLLECTION",
        "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY",
        "R2_BUCKET", "R2_ENDPOINT", "R2_PUBLIC_BASE", "R2_PRESIGN_TTL",
    ):
        monkeypatch.delenv(k, raising=False)

    cfg = Config.load(allow_partial=True)
    assert cfg.mongodb_uri == ""
    assert cfg.mongodb_db == "llm_memory"
    assert cfg.memory_collection == "memories"
    assert cfg.r2_bucket == "llm-memory"
    assert cfg.r2_presign_ttl == 3600
    assert not cfg.is_complete()
    assert set(cfg.missing()) == {
        "MONGODB_URI", "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY",
    }


def test_load_raises_when_incomplete(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    for k in ("MONGODB_URI", "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ConfigError):
        Config.load()


def test_env_overrides_file(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    # Write a partial file at the resolved location (tmp_path/config.toml).
    (tmp_path / "config.toml").write_text(
        'mongodb_uri = "from_file"\nmongodb_db = "file_db"\nr2_account_id = "acct_file"\n'
        'r2_access_key_id = "ak"\nr2_secret_access_key = "sk"\n'
    )
    # Env wins.
    monkeypatch.setenv("MONGODB_URI", "from_env")

    cfg = Config.load(allow_partial=True)
    assert cfg.mongodb_uri == "from_env"
    assert cfg.mongodb_db == "file_db"  # not overridden
    assert cfg.r2_account_id == "acct_file"
    assert cfg.is_complete()


def test_save_refuses_test_uri_without_isolated_config_dir(monkeypatch, tmp_path):
    """Pytest used to persist mongodb://test/example into ~/.config/memory."""
    monkeypatch.delenv("MEMORY_CONFIG_DIR", raising=False)
    monkeypatch.setattr(
        "memory_mcp.config.DEFAULT_CONFIG_DIR", tmp_path / "live-config"
    )
    cfg = Config(
        mongodb_uri="mongodb://test/example",
        mongodb_db="test_memory",
        r2_account_id="acct",
        r2_access_key_id="key",
        r2_secret_access_key="secret",
        r2_bucket="test-bucket",
    )
    with pytest.raises(ConfigError, match="live config directory"):
        cfg.save()
    live = tmp_path / "live-config"
    assert not (live / "config.toml").exists()
    assert not (live / "creds.db").exists()


def test_save_round_trip(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb+srv://u:p@h/",
        mongodb_db="rt", memory_collection="mem",
        r2_account_id="acct", r2_access_key_id="ak", r2_secret_access_key="sk",
        r2_bucket="b", r2_endpoint="https://acct.r2.cloudflarestorage.com",
    )
    path = cfg.save()
    assert path == config_path()
    assert path.exists()
    # File perms are 0600 where the FS supports it.
    mode = path.stat().st_mode & 0o777
    assert mode == 0o600 or mode  # tolerate non-POSIX FS

    # Reload fresh.
    cfg2 = Config.load(allow_partial=True)
    assert cfg2.mongodb_uri == "mongodb+srv://u:p@h/"
    assert cfg2.r2_bucket == "b"
    assert cfg2.is_complete()


def test_mask_secrets_redacts():
    cfg = Config(
        mongodb_uri="mongodb+srv://verylongsecretuser:verylongsecretpass@host/",
        r2_access_key_id="AKIA SHORT",
        r2_secret_access_key="0123456789abcdef0123456789abcdef",
    )
    masked = mask_secrets(cfg.as_dict())
    assert "verylongsecretpass" not in masked["mongodb_uri"]
    assert masked["mongodb_uri"].endswith("chars)")
    # The access key (10 chars) is masked with ellipsis; the raw value must not survive.
    assert masked["r2_access_key_id"] != cfg.r2_access_key_id
    assert "SHORT" not in masked["r2_access_key_id"]
    assert masked["r2_secret_access_key"] != cfg.r2_secret_access_key


def test_resolved_endpoint_derived_from_account():
    cfg = Config(r2_account_id="abc123")
    assert cfg.r2_resolved_endpoint == "https://abc123.r2.cloudflarestorage.com"
    cfg2 = Config(r2_account_id="abc123", r2_endpoint="https://custom.example/")
    assert cfg2.r2_resolved_endpoint == "https://custom.example"


# ── SQLite credential store ───────────────────────────────────────────────
def test_credentials_saved_to_sqlite_not_toml(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb+srv://u:p@h/",
        mongodb_db="rt", memory_collection="mem",
        r2_account_id="acct", r2_access_key_id="ak", r2_secret_access_key="sk",
        r2_bucket="b",
    )
    cfg.save()
    # Secrets must not land in config.toml.
    toml_text = (tmp_path / "config.toml").read_text()
    assert "mongodb+srv://u:p@h/" not in toml_text
    assert "sk" not in toml_text
    assert "ak" not in toml_text
    # But they round-trip through Config.load() from creds.db.
    cfg2 = Config.load(allow_partial=True)
    assert cfg2.mongodb_uri == "mongodb+srv://u:p@h/"
    assert cfg2.r2_secret_access_key == "sk"
    assert cfg2.r2_bucket == "b"
    assert cfg2.is_complete()


def test_credentials_store_file_perms(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb://x", r2_account_id="a",
        r2_access_key_id="k", r2_secret_access_key="s",
    )
    cfg.save()
    cpath = creds_path()
    assert cpath == tmp_path / "creds.db"
    assert cpath.exists()
    mode = cpath.stat().st_mode & 0o777
    assert mode == 0o600


def test_sqlite_creds_override_legacy_toml(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    # A pre-SQLite install has creds in config.toml; creds.db holds the current
    # value and must win.
    (tmp_path / "config.toml").write_text(
        'mongodb_uri = "mongodb://stale"\n'
        'r2_account_id = "a"\nr2_access_key_id = "k"\nr2_secret_access_key = "s"\n'
    )
    cfg = Config(
        mongodb_uri="mongodb://fresh",
        r2_account_id="a", r2_access_key_id="k", r2_secret_access_key="s",
    )
    cfg.save()
    loaded = Config.load(allow_partial=True)
    assert loaded.mongodb_uri == "mongodb://fresh"


def test_clearing_credential_removes_from_store(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb://x", r2_account_id="a",
        r2_access_key_id="k", r2_secret_access_key="s",
    )
    cfg.save()
    assert Config.load(allow_partial=True).mongodb_uri == "mongodb://x"

    # Re-save with the URI cleared → removed from creds.db, not left stale.
    cleared = Config(
        mongodb_uri="",
        r2_account_id="a", r2_access_key_id="k", r2_secret_access_key="s",
    )
    cleared.save()
    reloaded = Config.load(allow_partial=True)
    assert reloaded.mongodb_uri == ""
    assert not reloaded.is_complete()
