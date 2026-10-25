"""Wrangler credential discovery — mocked CLI, no live Cloudflare calls."""

from __future__ import annotations

import json

from memory_mcp.config import Config
from memory_mcp.wrangler_creds import (
    WranglerAccount,
    WranglerDiscovery,
    apply_to_config,
    clear_cache,
    discover,
    fill_config,
    token_kind,
)


class FakeProc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


AI_ACCT = "876952dffd97168515448bd832fc2fec"
R2_ACCT = "a8fe8c3b9dea542f19a152fa8df098c0"
OAUTH = "cfoat_" + ("x" * 87)

WHO_AI = {
    "loggedIn": True,
    "authType": "OAuth Token",
    "email": "devs@example.com",
    "accounts": [{"id": AI_ACCT, "name": "AI account"}],
}
WHO_R2 = {
    "loggedIn": True,
    "authType": "API Token",
    "email": "",
    "accounts": [{"id": R2_ACCT, "name": "R2 account"}],
}
TOK_OAUTH = {"type": "oauth", "token": OAUTH}


def _install_wrangler(monkeypatch, runner):
    import memory_mcp.wrangler_creds as wc

    monkeypatch.setattr(wc, "find_wrangler", lambda: "/usr/bin/wrangler")
    monkeypatch.setattr(wc, "_run_wrangler", runner)
    monkeypatch.setattr(wc, "_cf_json", lambda *a, **k: (500, {"success": False}))
    clear_cache()


def test_token_kind():
    assert token_kind(OAUTH) == "oauth"
    assert token_kind("cfat_" + "y" * 20) == "account_token"
    assert token_kind("deadbeef") == "api_token"
    assert token_kind("") == ""


def test_discover_prefers_clean_env_when_cf_api_token_set(monkeypatch):
    calls = []

    def runner(args, *, wrangler, clean, timeout=45):
        calls.append((tuple(args), clean))
        if args[0] == "whoami":
            body = WHO_AI if clean else WHO_R2
            return FakeProc(stdout=json.dumps(body))
        return FakeProc(stdout=json.dumps(TOK_OAUTH))

    _install_wrangler(monkeypatch, runner)
    monkeypatch.setenv("CF_API_TOKEN", "cfat_r2_dashboard_token")
    d = discover(probe=False, use_cache=False)
    assert d.ok
    assert d.used_clean_env is True
    assert d.env_overrides == ["CF_API_TOKEN"]
    assert d.env_token_kind == "account_token"
    assert d.accounts[0].id == AI_ACCT
    assert d.token == OAUTH
    assert d.token not in json.dumps(d.public_dict())
    assert ("whoami", "--json") in [c[0] for c in calls]
    # Dirty env must not be used when OAuth works.
    assert all(clean for _args, clean in calls)


def test_discover_parses_json_with_banner(monkeypatch):
    def runner(args, *, wrangler, clean, timeout=45):
        if args[0] == "whoami":
            return FakeProc(stdout="npm warn deprecated\n" + json.dumps(WHO_AI))
        return FakeProc(stdout=json.dumps(TOK_OAUTH))

    _install_wrangler(monkeypatch, runner)
    d = discover(probe=False, use_cache=False)
    assert d.ok and d.email == "devs@example.com"


def test_discover_falls_back_to_env_when_oauth_missing(monkeypatch):
    def runner(args, *, wrangler, clean, timeout=45):
        if clean:
            return FakeProc(stderr="Not logged in", returncode=1)
        if args[0] == "whoami":
            return FakeProc(stdout=json.dumps(WHO_R2))
        return FakeProc(stdout=json.dumps({"type": "api_token", "token": "cfat_env"}))

    _install_wrangler(monkeypatch, runner)
    monkeypatch.setenv("CF_API_TOKEN", "cfat_env")
    d = discover(probe=False, use_cache=False)
    assert d.ok
    assert d.used_clean_env is False
    assert d.accounts[0].id == R2_ACCT


def test_discover_missing_binary(monkeypatch):
    import memory_mcp.wrangler_creds as wc

    monkeypatch.setattr(wc, "find_wrangler", lambda: "")
    d = discover(use_cache=False)
    assert not d.ok
    assert "not found" in d.error


def test_cache_does_not_store_when_use_cache_false(monkeypatch):
    n = {"who": 0}

    def runner(args, *, wrangler, clean, timeout=45):
        if args[0] == "whoami":
            n["who"] += 1
            return FakeProc(stdout=json.dumps(WHO_AI))
        return FakeProc(stdout=json.dumps(TOK_OAUTH))

    _install_wrangler(monkeypatch, runner)
    discover(probe=False, use_cache=False)
    discover(probe=False, use_cache=False)
    assert n["who"] == 2
    discover(probe=False, use_cache=True)
    discover(probe=False, use_cache=True)
    assert n["who"] == 3


def test_cache_invalidates_when_env_overrides_change(monkeypatch):
    n = {"who": 0}

    def runner(args, *, wrangler, clean, timeout=45):
        if args[0] == "whoami":
            n["who"] += 1
            return FakeProc(stdout=json.dumps(WHO_AI))
        return FakeProc(stdout=json.dumps(TOK_OAUTH))

    _install_wrangler(monkeypatch, runner)
    monkeypatch.delenv("CF_API_TOKEN", raising=False)
    discover(probe=False, use_cache=True)
    discover(probe=False, use_cache=True)
    assert n["who"] == 1  # second call hit the cache
    monkeypatch.setenv("CF_API_TOKEN", "cfat_elsewhere")
    discover(probe=False, use_cache=True)
    assert n["who"] == 2  # env change forced a fresh discovery


def test_fill_config_does_not_copy_r2_s3_keys():
    disc = WranglerDiscovery(
        logged_in=True,
        token=OAUTH,
        token_type="oauth",
        accounts=[
            WranglerAccount(
                id=AI_ACCT, name="AI", ai_status="ok", ai_dims=768, r2_status="disabled"
            )
        ],
    )
    cfg = Config(
        mongodb_uri="mongodb+srv://keep-me",
        r2_account_id="r2acct",
        r2_access_key_id="AKIA",
        r2_secret_access_key="secret",
        r2_bucket="llm-memory",
    )
    filled = fill_config(cfg, disc, replace_token=True)
    assert filled.cf_api_token == OAUTH
    assert filled.cf_account_id == AI_ACCT
    assert filled.mongodb_uri == "mongodb+srv://keep-me"
    assert filled.r2_access_key_id == "AKIA"
    assert filled.r2_secret_access_key == "secret"
    assert filled.r2_account_id == "r2acct"


def test_apply_to_config_fill_r2_never_copies_s3_keys():
    disc = WranglerDiscovery(
        logged_in=True,
        token=OAUTH,
        accounts=[
            WranglerAccount(
                id=R2_ACCT,
                name="R2",
                r2_status="ok",
                r2_buckets=["llm-memory"],
                ai_status="auth",
            )
        ],
    )
    cfg = apply_to_config(Config(), disc, save_token=False, fill_r2=True)
    assert cfg.r2_account_id == R2_ACCT
    assert cfg.r2_bucket == "llm-memory"
    assert cfg.r2_access_key_id == ""
    assert cfg.r2_secret_access_key == ""
    assert cfg.cf_api_token == ""  # oauth not persisted by default
    assert cfg.cf_account_id == R2_ACCT


def test_save_credentials_false_skips_creds_db(tmp_path, monkeypatch):
    from memory_mcp.config import creds_path

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    cfg = Config(
        mongodb_uri="mongodb://test/example",
        cf_account_id=AI_ACCT,
        embedding_provider="cloudflare",
    )
    path = cfg.save(credentials=False)
    assert path.exists()
    assert "cloudflare" in path.read_text()
    assert not creds_path().exists()
