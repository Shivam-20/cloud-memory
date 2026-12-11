"""Tests for the multi-user account store."""

from __future__ import annotations

import pytest

from memory_mcp.web.users import (
    ROLE_SCOPES,
    SignupStore,
    UserStore,
    hash_password,
    normalize_role,
    users_path,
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


def test_user_management_grants_and_workspace_access_defaults():
    store = UserStore()
    viewer = store.create(username="viewer", password="pw")
    assert viewer.permissions == []
    assert viewer.workspace_access == "selected"
    assert viewer.allowed_workspaces == []

    granted = store.create(
        username="granted", password="pw", role="editor",
        permissions=["tag:manage"], workspace_access="selected",
        allowed_workspaces=["alpha", " alpha ", "__unassigned__"],
    )
    assert granted.permissions == ["tag:manage"]
    assert granted.workspace_access == "selected"
    assert granted.allowed_workspaces == ["alpha", "__unassigned__"]

    admin = store.create(username="admin-user", password="pw", role="admin")
    assert set(admin.permissions) == {"workspace:manage", "tag:manage"}
    assert admin.workspace_access == "all"
    assert admin.allowed_workspaces == []


def test_user_grant_validation_and_update():
    store = UserStore()
    store.create(username="editor", password="pw", role="editor")
    with pytest.raises(ValueError, match="invalid management permission"):
        store.update("editor", permissions=["memory:write"])
    with pytest.raises(ValueError, match="workspace_access"):
        store.update("editor", workspace_access="some")

    updated = store.update(
        "editor", permissions=["workspace:manage"],
        workspace_access="selected", allowed_workspaces=["alpha"],
    )
    assert updated.permissions == ["workspace:manage"]
    assert updated.workspace_access == "selected"
    assert updated.allowed_workspaces == ["alpha"]
    all_access = store.update("editor", workspace_access="all", allowed_workspaces=["alpha"])
    assert all_access.workspace_access == "all"
    assert all_access.allowed_workspaces == []


def test_legacy_user_defaults_to_all_workspaces():
    from memory_mcp.mongo_db import get_db

    get_db()["users"].insert_one({
        "_id": "legacy-user", "username": "legacy-user", "role": "viewer",
        "password_hash": hash_password("pw"), "created_at": 1, "disabled": 0,
    })
    legacy = UserStore().get("legacy-user")
    assert legacy.workspace_access == "all"
    assert legacy.allowed_workspaces == []
    assert legacy.permissions == []


def test_normalize_role():
    assert normalize_role("ADMIN") == "admin"
    with pytest.raises(ValueError):
        normalize_role("root")


def test_role_scopes():
    assert ROLE_SCOPES["viewer"] == ["memory:read"]
    assert "memory:write" in ROLE_SCOPES["editor"]
    assert "admin" in ROLE_SCOPES["admin"]


def test_signup_approve_and_deny():
    reqs = SignupStore()
    rec = reqs.request(username="dana", password="pw", full_name="Dana", note="please")
    assert rec.status == "pending"
    assert len(reqs.list_pending()) == 1
    user = reqs.approve(rec.id, "editor")
    assert user is not None and user.role == "editor"
    assert UserStore().verify("dana", "pw") is not None
    assert reqs.list_pending() == []

    rec2 = reqs.request(username="erin", password="pw")
    assert reqs.deny(rec2.id) is True
    assert reqs.approve(rec2.id) is None
    assert UserStore().get("erin") is None


def test_sqlite_users_db_migrates_once(tmp_path, monkeypatch):
    import sqlite3

    import mongomock

    from memory_mcp.web import users as users_mod

    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    sqlite_path = users_path()
    conn = sqlite3.connect(str(sqlite_path))
    conn.execute(
        "CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, "
        "role TEXT NOT NULL, created_at INTEGER NOT NULL, disabled INTEGER NOT NULL DEFAULT 0, "
        "full_name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', "
        "note TEXT NOT NULL DEFAULT '', last_login_at INTEGER)"
    )
    conn.execute(
        "INSERT INTO users (username, password_hash, role, created_at, disabled) "
        "VALUES (?, ?, ?, ?, 0)",
        ("migrated", hash_password("oldpw"), "editor", 1_700_000_000),
    )
    conn.commit()
    conn.close()

    users_mod.bind_mongo_client(mongomock.MongoClient(), db="migrate_test")
    s = UserStore()
    got = s.get("migrated")
    assert got is not None and got.role == "editor"
    assert s.verify("migrated", "oldpw") is not None
    assert sqlite_path.with_name("users.db.migrated-to-mongo").is_file()
    assert not sqlite_path.is_file()
