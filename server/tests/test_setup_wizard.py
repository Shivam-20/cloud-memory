"""Setup modes: hosted API validation and the self-host round trip."""

from __future__ import annotations

import pytest
from rich.console import Console

from memory_mcp import setup_wizard as wiz
from memory_mcp.config import Config

CONSOLE = Console(quiet=True)


def _self_host_cfg() -> Config:
    return Config(
        mongodb_uri="mongodb://x/y",
        mongodb_db="db",
        memory_collection="mem",
        r2_account_id="a",
        r2_access_key_id="k",
        r2_secret_access_key="s",
        r2_bucket="b",
        r2_endpoint="https://a.r2.cloudflarestorage.com",
    )


def _hosted_cfg() -> Config:
    return Config(
        memory_api_base="https://memory.example",
        memory_api_token="mem_tok_test",
    )


class FakeStore:
    """Records the probe lifecycle; `behaviour` simulates check failures."""

    def __init__(self, cfg, *, behaviour="ok"):
        self.cfg = cfg
        self.behaviour = behaviour
        self.title = ""
        self.mid = "probe1"
        self.deleted = False

    def store(self, *, title, content, tags=None, **kw):
        self.title = title
        return {"id": self.mid}

    def search(self, query, **kw):
        return [{"id": self.mid}] if self.behaviour == "ok" else []

    def get(self, mid, **kw):
        title = self.title if self.behaviour == "ok" else "wrong-title"
        return {"id": mid, "title": title}

    def delete(self, mid):
        self.deleted = True


# ── hosted mode ─────────────────────────────────────────────────────────
def test_hosted_check_passes_without_local_backends(monkeypatch):
    seen = {}

    def fake_get(url, token, **kw):
        seen["url"] = url
        seen["token"] = token
        return 200, {"memories": []}

    monkeypatch.setattr(wiz, "_http_get_json", fake_get)
    code = wiz.run_setup(check_only=True, cfg=_hosted_cfg())
    assert code == 0
    assert seen["url"] == "https://memory.example/api/memories?limit=1"
    assert seen["token"] == "mem_tok_test"


def test_hosted_check_rejects_bad_token(monkeypatch):
    monkeypatch.setattr(wiz, "_http_get_json", lambda url, token, **kw: (401, None))
    assert wiz.run_setup(check_only=True, cfg=_hosted_cfg()) == 1


def test_hosted_save_needs_no_mongo_or_r2(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(wiz, "_http_get_json", lambda url, token, **kw: (200, {}))

    def boom(*args, **kwargs):  # self-host checks must never run in hosted mode
        raise AssertionError("self-host check ran in hosted mode")

    monkeypatch.setattr(wiz, "_check_mongo", boom)
    monkeypatch.setattr(wiz, "_check_r2", boom)
    monkeypatch.setattr(wiz.mcp_install, "install_all", lambda **kw: [])

    code = wiz._save_and_check_hosted(_hosted_cfg(), False, CONSOLE, mcp=True)
    assert code == 0
    assert (tmp_path / "config.toml").exists()


# ── self-host round trip ────────────────────────────────────────────────
def test_roundtrip_success_deletes_probe(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    instances = []

    def factory(cfg):
        s = FakeStore(cfg)
        instances.append(s)
        return s

    import memory_mcp.store as store_mod

    monkeypatch.setattr(store_mod, "MemoryStore", factory)
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)
    monkeypatch.setattr(wiz.mcp_install, "install_all", lambda **kw: [])

    code = wiz._save_and_check(_self_host_cfg(), False, CONSOLE, mcp=False)
    assert code == 0
    assert (tmp_path / "config.toml").exists()
    assert len(instances) == 1
    assert instances[0].title.startswith("setup-check-")
    assert instances[0].deleted is True


def test_roundtrip_search_miss_blocks_save(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))

    import memory_mcp.store as store_mod

    monkeypatch.setattr(store_mod, "MemoryStore", lambda cfg: FakeStore(cfg, behaviour="miss"))
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)

    code = wiz._save_and_check(_self_host_cfg(), False, CONSOLE, mcp=False)
    assert code == 1
    assert not (tmp_path / "config.toml").exists()


def test_roundtrip_fetch_mismatch_blocks_save(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))

    import memory_mcp.store as store_mod

    monkeypatch.setattr(
        store_mod, "MemoryStore", lambda cfg: FakeStore(cfg, behaviour="wrong")
    )
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)

    code = wiz._save_and_check(_self_host_cfg(), False, CONSOLE, mcp=False)
    assert code == 1
    assert not (tmp_path / "config.toml").exists()


def test_roundtrip_store_exception_blocks_save(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))

    import memory_mcp.store as store_mod

    class Broken(FakeStore):
        def store(self, **kw):
            raise RuntimeError("r2 write refused")

    monkeypatch.setattr(store_mod, "MemoryStore", lambda cfg: Broken(cfg))
    monkeypatch.setattr(wiz, "_check_mongo", lambda c, con: True)
    monkeypatch.setattr(wiz, "_check_r2", lambda c, con: True)

    code = wiz._save_and_check(_self_host_cfg(), False, CONSOLE, mcp=False)
    assert code == 1
    assert not (tmp_path / "config.toml").exists()


@pytest.mark.parametrize("cfg", [_hosted_cfg(), Config()])
def test_configured_mode_detection(cfg):
    expected = "hosted" if cfg.memory_api_token else "self-hosted"
    assert wiz._configured_mode(cfg) == expected
