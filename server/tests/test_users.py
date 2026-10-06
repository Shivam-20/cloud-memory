"""Tests for the multi-user account store."""

from __future__ import annotations

import pytest

from memory_mcp.web.users import (
    ROLE_SCOPES,
    UserStore,
    hash_password,
    normalize_role,
    verify_password,
)


def test_hash_verify_roundtrip():
    h = hash_password("s3cret")
    assert h.startswith("pbkdf2$")
    assert verify_password("s3cret", h) is True
    assert verify_password("wrong", h) is False


def test_create_and_verify(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    s = UserStore()
    u = s.create(username="alice", password="pw", role="editor")
    assert u.role == "editor"
    assert s.verify("alice", "pw") is not None
    assert s.verify("alice", "nope") is None
    assert s.verify("ghost", "pw") is None


def test_create_duplicate_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    s = UserStore()
    s.create(username="bob", password="pw")
    with pytest.raises(ValueError):
        s.create(username="bob", password="pw")


def test_update_disable_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    s = UserStore()
    s.create(username="carol", password="pw", role="viewer")
    assert s.update("carol", role="admin").role == "admin"
    assert s.update("carol", disabled=True).disabled == 1
    assert s.verify("carol", "pw") is None  # disabled users can't log in
    assert s.delete("carol") is True
    assert s.get("carol") is None


def test_normalize_role():
    assert normalize_role("ADMIN") == "admin"
    with pytest.raises(ValueError):
        normalize_role("root")


def test_role_scopes():
    assert ROLE_SCOPES["viewer"] == ["memory:read"]
    assert "memory:write" in ROLE_SCOPES["editor"]
    assert "admin" in ROLE_SCOPES["admin"]
