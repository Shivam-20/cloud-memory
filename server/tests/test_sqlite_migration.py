"""Legacy tokens.db / oauth.db → Mongo import, and Mongo-side single-use guarantees."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing

import pytest
from typer.testing import CliRunner

from memory_mcp import cli, mongo_db, sqlite_migration
from memory_mcp.web.api_tokens import TOKEN_PREFIX, TokenStore, _hash_secret
from memory_mcp.web.oauth_store import OAuthTokenStore, pkce_challenge
from memory_mcp.webhooks import WebhookStore

pytest.importorskip("mongomock")

RESOURCE = "https://memory.example/api/mcp"
REDIRECT = "http://127.0.0.1:8765/callback"


def _seed_legacy_tokens_db(path, plaintext: str) -> None:
    """Oldest supported schema: no memory_access/allowlists/scope_acl/for_user/secret."""
    with closing(sqlite3.connect(str(path))) as conn, conn:
        conn.execute(
            """CREATE TABLE api_tokens (
                 id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
                 token_prefix TEXT NOT NULL, scopes TEXT NOT NULL, expires_at INTEGER,
                 created_at INTEGER NOT NULL, revoked_at INTEGER, last_used_at INTEGER,
                 last_used_ip TEXT, allowed_ips TEXT, created_by TEXT NOT NULL)"""
        )
        conn.execute(
            "INSERT INTO api_tokens VALUES (?,?,?,?,?,NULL,?,NULL,NULL,NULL,?,?)",
            (
                "tok_legacy00000001", "legacy", _hash_secret(plaintext), plaintext[:16] + "…",
                '["memory:read"]', 1_700_000_000, '["10.0.0.0/8"]', "admin",
            ),
        )
        conn.execute(
            "CREATE TABLE token_usage (token_id TEXT NOT NULL, day TEXT NOT NULL,"
            " requests INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (token_id, day))"
        )
        conn.execute(
            "INSERT INTO token_usage VALUES ('tok_legacy00000001', ?, 7)",
            (time.strftime("%Y-%m-%d", time.gmtime()),),
        )
        conn.execute(
            "CREATE TABLE webhooks (id TEXT PRIMARY KEY, url TEXT NOT NULL,"
            " events TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL DEFAULT 1,"
            " created_at INTEGER NOT NULL)"
        )
        conn.execute(
            "INSERT INTO webhooks VALUES ('hook_b', 'https://b.example/h', '[]', 0, 1700000001)"
        )
        conn.execute(
            "INSERT INTO webhooks VALUES ('hook_a', 'https://a.example/h',"
            " '[\"memory.stored\"]', 1, 1700000000)"
        )


def _legacy_plaintext() -> str:
    return f"{TOKEN_PREFIX}tok_legacy00000001_secret-value"


def test_tokens_db_imports_once_and_is_renamed(tmp_path):
    path = tmp_path / "tokens.db"
    plaintext = _legacy_plaintext()
    _seed_legacy_tokens_db(path, plaintext)

    store = TokenStore()
    rec = store.verify(plaintext, client_ip="10.1.2.3")
    assert rec is not None
    assert rec.memory_access == "all"  # pre-memory_access rows were all-access
    assert rec.workspace_access == "all"  # legacy tokens without project limits stay unrestricted
    assert rec.allowed_workspaces == []
    assert rec.allowed_ips == ["10.0.0.0/8"]
    assert rec.allowed_projects == [] and rec.for_user == "" and rec.scope_acl == 0
    assert store.usage_totals()[rec.id] == 8  # 7 migrated + this verify

    hooks = WebhookStore().list()
    assert [h["id"] for h in hooks] == ["hook_a", "hook_b"]  # created_at order
    assert hooks[0]["events"] == ["memory.stored"]
    assert hooks[1]["enabled"] is False and hooks[1]["secret_set"] is False

    assert not path.exists()
    assert (tmp_path / "tokens.db.migrated-to-mongo").is_file()

    again = sqlite_migration.migrate_tokens_db(mongo_db.get_db())
    assert again["present"] is False


def test_non_empty_collection_is_not_overwritten(tmp_path):
    kept, _ = TokenStore().create(name="already-in-mongo", scopes=["memory:read"])
    _seed_legacy_tokens_db(tmp_path / "tokens.db", _legacy_plaintext())

    report = sqlite_migration.migrate_tokens_db(mongo_db.get_db())
    assert report["tables"]["api_tokens"]["skipped"] == "collection not empty"
    assert report["tables"]["webhooks"]["imported"] == 2
    assert [t.id for t in TokenStore().list()] == [kept.id]
    assert TokenStore().verify(_legacy_plaintext()) is None


def test_dry_run_writes_nothing(tmp_path):
    path = tmp_path / "tokens.db"
    _seed_legacy_tokens_db(path, _legacy_plaintext())

    report = sqlite_migration.migrate_tokens_db(mongo_db.get_db(), dry_run=True)
    assert report["tables"]["api_tokens"]["would_import"] == 1
    assert report["tables"]["webhooks"]["would_import"] == 2
    assert path.exists()
    assert mongo_db.get_db()["api_tokens"].count_documents({}) == 0


def test_cli_migrate_sqlite_dry_run_then_real(tmp_path):
    path = tmp_path / "tokens.db"
    _seed_legacy_tokens_db(path, _legacy_plaintext())
    runner = CliRunner()

    dry = runner.invoke(cli.app, ["migrate-sqlite", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "would import 1" in dry.output
    assert path.exists()

    real = runner.invoke(cli.app, ["migrate-sqlite"])
    assert real.exit_code == 0, real.output
    assert "imported 1" in real.output
    assert not path.exists()


def test_oauth_db_imports_clients_consents_and_tokens(tmp_path):
    path = tmp_path / "oauth.db"
    access = "moa_legacy-token"
    now = int(time.time())
    with closing(sqlite3.connect(str(path))) as conn, conn:
        conn.execute(
            "CREATE TABLE oauth_clients (client_id TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " redirect_uris TEXT NOT NULL, scopes TEXT NOT NULL, created_at INTEGER NOT NULL,"
            " revoked_at INTEGER)"
        )
        conn.execute(
            "INSERT INTO oauth_clients VALUES ('mcpc_old', 'Old', ?, '[\"memory:read\"]', ?, NULL)",
            (f'["{REDIRECT}"]', now),
        )
        conn.execute(
            "CREATE TABLE oauth_consents (subject TEXT NOT NULL, client_id TEXT NOT NULL,"
            " scopes TEXT NOT NULL, updated_at INTEGER NOT NULL,"
            " PRIMARY KEY (subject, client_id))"
        )
        conn.execute(
            "INSERT INTO oauth_consents VALUES ('alice', 'mcpc_old', '[\"memory:read\"]', ?)",
            (now,),
        )
        conn.execute(
            """CREATE TABLE oauth_tokens (
              token_hash TEXT PRIMARY KEY, family_id TEXT NOT NULL, kind TEXT NOT NULL,
              subject TEXT NOT NULL, client_id TEXT NOT NULL, scopes TEXT NOT NULL,
              resource TEXT NOT NULL, expires_at INTEGER NOT NULL, revoked_at INTEGER,
              created_at INTEGER NOT NULL, last_used_at INTEGER)"""
        )
        conn.execute(
            "INSERT INTO oauth_tokens VALUES (?, 'fam', 'access', 'alice', 'mcpc_old',"
            " '[\"memory:read\"]', ?, ?, NULL, ?, NULL)",
            (__import__("hashlib").sha256(access.encode()).hexdigest(), RESOURCE, now + 600, now),
        )

    store = OAuthTokenStore()
    client = store.get_client("mcpc_old")
    assert client is not None and client.redirect_uris == [REDIRECT]
    assert store.has_consent("alice", "mcpc_old", ["memory:read"])
    tok = store.verify_access(access, RESOURCE)
    assert tok is not None and tok.subject == "alice"
    doc = mongo_db.get_db()["oauth_tokens"].find_one({"_id": tok.token_hash})
    assert doc["expires_dt"] is not None
    assert (tmp_path / "oauth.db.migrated-to-mongo").is_file()


def test_code_is_single_use():
    store = OAuthTokenStore()
    client = store.register_client("c", [REDIRECT], ["memory:read"])
    verifier = "v" * 48
    store.save_code(
        "moc_code", client.client_id, "alice", ["memory:read"], RESOURCE, REDIRECT,
        pkce_challenge(verifier),
    )
    first = store.consume_code("moc_code", client.client_id, REDIRECT, verifier, RESOURCE)
    second = store.consume_code("moc_code", client.client_id, REDIRECT, verifier, RESOURCE)
    assert first is not None and first.subject == "alice"
    assert second is None


def test_failed_code_attempt_burns_the_code():
    store = OAuthTokenStore()
    client = store.register_client("c", [REDIRECT], ["memory:read"])
    verifier = "v" * 48
    store.save_code(
        "moc_code", client.client_id, "alice", ["memory:read"], RESOURCE, REDIRECT,
        pkce_challenge(verifier),
    )
    assert store.consume_code("moc_code", client.client_id, REDIRECT, "wrong", RESOURCE) is None
    assert store.consume_code("moc_code", client.client_id, REDIRECT, verifier, RESOURCE) is None


def test_refresh_rotates_once_and_reuse_revokes_family():
    store = OAuthTokenStore()
    issued = store.issue_tokens("alice", "mcpc_x", ["memory:read"], RESOURCE)
    rotated = store.rotate_refresh(issued["refresh_token"], RESOURCE, "mcpc_x")
    assert rotated is not None
    assert store.verify_access(rotated["access_token"], RESOURCE) is not None

    assert store.rotate_refresh(issued["refresh_token"], RESOURCE, "mcpc_x") is None
    assert store.verify_access(rotated["access_token"], RESOURCE) is None
    assert store.rotate_refresh(rotated["refresh_token"], RESOURCE, "mcpc_x") is None


def test_touch_throttles_last_used_writes():
    store = TokenStore()
    rec, plaintext = store.create(name="t", scopes=["memory:read"])
    store.verify(plaintext, client_ip="1.1.1.1")
    first = store.get(rec.id).last_used_at
    coll = mongo_db.get_db()["api_tokens"]
    coll.update_one({"_id": rec.id}, {"$set": {"last_used_at": first - 5}})

    store.verify(plaintext, client_ip="1.1.1.1")
    assert store.get(rec.id).last_used_at == first - 5  # within the interval, same IP

    store.verify(plaintext, client_ip="2.2.2.2")
    after = store.get(rec.id)
    assert after.last_used_ip == "2.2.2.2" and after.last_used_at >= first
    assert store.usage_totals()[rec.id] == 3


def test_admin_token_routes_return_503_without_mongo(monkeypatch):
    from fastapi.testclient import TestClient

    from memory_mcp.web import app as app_mod

    monkeypatch.delenv("MEMORY_ADMIN_PASSWORD", raising=False)
    mongo_db.bind_test_client(None)
    r = TestClient(app_mod.app).get("/api/tokens")
    assert r.status_code == 503
    assert r.json()["code"] == "mongo_unavailable"


def test_token_verify_fails_closed_without_mongo(monkeypatch):
    mongo_db.bind_test_client(None)
    assert TokenStore().verify(f"{TOKEN_PREFIX}tok_abc_def") is None
    assert OAuthTokenStore().verify_access("moa_nope", RESOURCE) is None
