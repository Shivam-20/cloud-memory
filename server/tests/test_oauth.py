"""Tests for the built-in OAuth 2.1 server and remote MCP sign-in.

The full authorize/token flow is exercised through FastAPI's TestClient with
loopback redirect URIs, so no browser or network is needed.
"""

from __future__ import annotations

from typing import Optional

import os
import secrets
import urllib.parse

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from memory_mcp.web import app as app_mod  # noqa: E402
from memory_mcp.web import auth as auth_mod  # noqa: E402
from memory_mcp.web import oauth as oauth_mod  # noqa: E402
from memory_mcp.web.oauth_store import (  # noqa: E402
    OAuthTokenStore,
    pkce_challenge,
)

BASE = "https://memory.example"
RESOURCE = BASE + "/api/mcp"
REDIRECT = "http://127.0.0.1:8765/callback"
ADMIN_USER = "unit-" + secrets.token_hex(4)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("MEMORY_PUBLIC_BASE_URL", BASE)
    monkeypatch.setenv("MEMORY_ADMIN_USERNAME", ADMIN_USER)
    monkeypatch.setenv("MEMORY_ADMIN_PASSWORD", "unit-" + secrets.token_hex(8))
    monkeypatch.delenv("MEMORY_OAUTH_ALLOWED_REDIRECT_ORIGINS", raising=False)
    auth_mod.reset_login_limiter_for_tests()
    oauth_mod.reset_register_limiter_for_tests()
    oauth_mod.reset_token_limiter_for_tests()
    with TestClient(app_mod.app) as test_client:
        yield test_client
    auth_mod.reset_login_limiter_for_tests()
    oauth_mod.reset_register_limiter_for_tests()
    oauth_mod.reset_token_limiter_for_tests()


def _register(client, scope="memory:read memory:write", redirect=REDIRECT):
    response = client.post(
        "/oauth/register",
        json={"client_name": "test-client", "redirect_uris": [redirect], "scope": scope},
    )
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def _authorize_params(client_id, verifier, scope="memory:read memory:write", state="s1"):
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "scope": scope,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "state": state,
        "resource": RESOURCE,
    }


def _code(
    client, client_id, verifier, scope="memory:read memory:write",
    password: Optional[str] = None, username: str = ADMIN_USER,
):
    params = _authorize_params(client_id, verifier, scope)
    password = password or os.environ["MEMORY_ADMIN_PASSWORD"]
    page = client.get("/oauth/authorize", params=params)
    assert page.status_code == 200, page.text
    assert "Sign in to memory" in page.text
    response = client.post(
        "/oauth/authorize",
        data={**params, "username": username, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    parts = urllib.parse.urlsplit(response.headers["location"])
    query = urllib.parse.parse_qs(parts.query)
    assert query["state"] == ["s1"]
    return query["code"][0]


def _token(client, client_id, code, verifier):
    response = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": REDIRECT,
            "resource": RESOURCE,
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_discovery_metadata_and_challenge(client) -> None:
    resource = client.get("/.well-known/oauth-protected-resource").json()
    assert resource["resource"] == RESOURCE
    assert resource["authorization_servers"] == [BASE]
    assert "memory:write" in resource["scopes_supported"]
    assert "workspace:manage" in resource["scopes_supported"]
    assert "tag:manage" in resource["scopes_supported"]

    server = client.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == BASE
    assert server["token_endpoint"] == BASE + "/oauth/token"
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["grant_types_supported"] == ["authorization_code", "refresh_token"]

    response = client.post(
        "/api/mcp/",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert response.status_code == 401
    assert 'resource_metadata="https://memory.example/.well-known/oauth-protected-resource"' in (
        response.headers["www-authenticate"]
    )


def test_registration_validates_redirects(client) -> None:
    bad = client.post(
        "/oauth/register",
        json={"client_name": "bad", "redirect_uris": ["https://evil.example/cb"]},
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_redirect_uri"

    loopback = client.post(
        "/oauth/register",
        json={"client_name": "cli", "redirect_uris": [REDIRECT]},
    )
    assert loopback.status_code == 201
    assert loopback.json()["token_endpoint_auth_method"] == "none"
    assert loopback.json()["client_id"].startswith("mcpc_")
    assert loopback.json()["scope"] == "memory:read memory:write memory:delete"
    manager_client = client.post(
        "/oauth/register",
        json={"client_name": "org-manager", "redirect_uris": [REDIRECT], "scope": "memory:read tag:manage"},
    )
    assert manager_client.status_code == 201
    assert manager_client.json()["scope"] == "memory:read tag:manage"

    same_origin = client.post(
        "/oauth/register",
        json={"client_name": "web", "redirect_uris": [BASE + "/callback"]},
    )
    assert same_origin.status_code == 201


def test_authorize_requires_pkce_and_valid_credentials(client) -> None:
    client_id = _register(client)
    no_pkce = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT,
        },
    )
    assert no_pkce.status_code == 400

    verifier = secrets.token_urlsafe(48)
    params = _authorize_params(client_id, verifier)
    denied = client.post(
        "/oauth/authorize",
        data={**params, "username": ADMIN_USER, "password": "wrong"},
        follow_redirects=False,
    )
    assert denied.status_code == 401
    assert "Invalid username or password" in denied.text


def test_code_flow_pkce_and_single_use(client) -> None:
    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    code = _code(client, client_id, verifier)
    result = _token(client, client_id, code, verifier)
    assert result["token_type"] == "Bearer"
    assert result["scope"] == "memory:read memory:write"
    assert OAuthTokenStore().verify_access(result["access_token"], RESOURCE) is not None

    reused = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": REDIRECT,
        },
    )
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"

    second_verifier = secrets.token_urlsafe(48)
    second_code = _code(client, client_id, second_verifier)
    wrong_verifier = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": second_code,
            "code_verifier": secrets.token_urlsafe(48),
            "redirect_uri": REDIRECT,
        },
    )
    assert wrong_verifier.status_code == 400
    assert wrong_verifier.json()["error"] == "invalid_grant"
    # A failed redemption burns the code rather than leaving it replayable.
    replay = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": second_code,
            "code_verifier": second_verifier,
            "redirect_uri": REDIRECT,
        },
    )
    assert replay.status_code == 400


def test_refresh_rotation_and_revoke(client) -> None:
    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, client_id, _code(client, client_id, verifier), verifier)
    rotated = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert rotated.status_code == 200, rotated.text
    new_tokens = rotated.json()
    assert new_tokens["refresh_token"] != tokens["refresh_token"]

    stale = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert stale.status_code == 400
    assert stale.json()["error"] == "invalid_grant"

    revoke = client.post("/oauth/revoke", data={"token": new_tokens["access_token"]})
    assert revoke.status_code == 200
    assert OAuthTokenStore().verify_access(new_tokens["access_token"], RESOURCE) is None


def test_oauth_token_works_for_mcp_and_scope_is_enforced(client) -> None:
    read_only_client = _register(client, scope="memory:read")
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, read_only_client, _code(client, read_only_client, verifier, "memory:read"), verifier)
    headers = {"Authorization": "Bearer " + tokens["access_token"]}

    initialized = client.post(
        "/api/mcp/",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers=headers,
    )
    assert initialized.status_code in (200, 202), initialized.text

    write_call = client.post(
        "/api/mcp/",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_store", "arguments": {"content": "x"}},
        },
        headers=headers,
    )
    assert write_call.status_code == 403
    assert "memory:write" in write_call.json()["error"]


def test_refresh_token_is_bound_to_issuing_client(client) -> None:
    client_id = _register(client)
    other_client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, client_id, _code(client, client_id, verifier), verifier)

    wrong_client = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": other_client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert wrong_client.status_code == 400
    assert wrong_client.json()["error"] == "invalid_grant"


def test_refresh_token_replay_fails_after_rotation(client) -> None:
    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, client_id, _code(client, client_id, verifier), verifier)

    rotated = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["refresh_token"] != tokens["refresh_token"]

    replay = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"


def test_refresh_replay_revokes_whole_family(client) -> None:
    """Replaying a rotated refresh token must kill the new sibling too."""
    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, client_id, _code(client, client_id, verifier), verifier)

    rotated = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert rotated.status_code == 200, rotated.text

    # Reuse of the original token: theft signal -> family revocation.
    replay = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert replay.status_code == 400

    # The sibling minted by the earlier rotation must now be dead as well.
    sibling = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": rotated.json()["refresh_token"],
        },
    )
    assert sibling.status_code == 400
    assert sibling.json()["error"] == "invalid_grant"


def test_authorize_with_api_token(client) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    ts = TokenStore()
    _rec, plaintext = ts.create(
        name="test-mcp-token",
        scopes=["memory:read", "memory:write"],
        created_by=ADMIN_USER,
    )

    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    params = _authorize_params(client_id, verifier)

    response = client.post(
        "/oauth/authorize",
        data={**params, "auth_mode": "token", "token": plaintext},
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    parts = urllib.parse.urlsplit(response.headers["location"])
    query = urllib.parse.parse_qs(parts.query)
    code = query["code"][0]

    result = _token(client, client_id, code, verifier)
    assert result["token_type"] == "Bearer"
    assert result["scope"] == "memory:read memory:write"
    assert OAuthTokenStore().verify_access(result["access_token"], RESOURCE) is not None


def test_authorize_with_invalid_api_token(client) -> None:
    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    params = _authorize_params(client_id, verifier)

    denied = client.post(
        "/oauth/authorize",
        data={**params, "auth_mode": "token", "token": "mem_tok_bad_badsecret"},
        follow_redirects=False,
    )
    assert denied.status_code == 401
    assert "Invalid, expired, or revoked API token" in denied.text


def test_authorize_with_token_lacking_scopes(client) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    ts = TokenStore()
    _rec, plaintext = ts.create(
        name="readonly-token",
        scopes=["memory:read"],
        created_by=ADMIN_USER,
    )

    client_id = _register(client, scope="memory:delete")
    verifier = secrets.token_urlsafe(48)
    params = _authorize_params(client_id, verifier, scope="memory:delete")

    denied = client.post(
        "/oauth/authorize",
        data={**params, "auth_mode": "token", "token": plaintext},
        follow_redirects=False,
    )
    assert denied.status_code == 403
    assert "cannot grant the requested scopes" in denied.text


def _resolve_identity(access_token: str):
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/mcp/",
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {access_token}".encode())],
        "server": ("memory.example", 443),
        "scheme": "https",
        "root_path": "",
        "client": ("127.0.0.1", 12345),
    }
    return auth_mod.resolve_identity(Request(scope))


def _oauth_access_token(client, plaintext: str, scope="memory:read memory:write") -> dict:
    client_id = _register(client, scope=scope)
    verifier = secrets.token_urlsafe(48)
    params = _authorize_params(client_id, verifier, scope=scope)
    response = client.post(
        "/oauth/authorize",
        data={**params, "auth_mode": "token", "token": plaintext},
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(response.headers["location"]).query)
    return _token(client, client_id, query["code"][0], verifier)


def test_oauth_preserves_source_token_restrictions(client, monkeypatch) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    rec, plaintext = TokenStore().create(
        name="restricted",
        scopes=["memory:read", "memory:write"],
        memory_access="own",
        allowed_projects=["alpha"],
        workspace_access="selected",
        allowed_workspaces=["alpha"],
        allowed_tags=["work"],
        allowed_memory_scopes=["project"],
        scope_acl=True,
        expires_in_days=1,
        created_by=ADMIN_USER,
    )
    tokens = _oauth_access_token(client, plaintext)

    stored = OAuthTokenStore().verify_access(tokens["access_token"], RESOURCE)
    assert stored is not None
    assert stored.source_token_id == rec.id
    assert stored.memory_access == "own"
    assert stored.allowed_projects == ["alpha"]
    assert stored.workspace_access == "selected"
    assert stored.allowed_workspaces == ["alpha"]
    assert stored.allowed_tag_slugs == ["work"]
    assert stored.scope_acl is True

    identity, err = _resolve_identity(tokens["access_token"])
    assert err is None
    assert identity is not None
    assert identity.kind == "oauth"
    assert identity.token_id == rec.id
    assert identity.memory_owner() == rec.id
    assert identity.memory_access == "own"
    assert identity.allowed_projects == ["alpha"]
    assert identity.workspace_access == "selected"
    assert identity.allowed_workspaces == ["alpha"]
    assert identity.allowed_tags == ["work"]
    assert identity.allowed_tag_slugs == ["work"]
    assert identity.allowed_memory_scopes == ["project"]
    assert identity.scope_acl is True
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    from memory_mcp.access import can_access
    scoped_doc = {
        "owner": rec.id, "scope": "project", "workspace_slug": "alpha",
        "tag_slugs": ["work"], "organization_schema_version": 1,
    }
    assert can_access(identity, scoped_doc)
    assert not can_access(identity, {**scoped_doc, "workspace_slug": "beta"})
    assert not can_access(identity, {**scoped_doc, "owner": "tok_other"})

    rotated = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": _client_id_for(tokens),
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert rotated.status_code == 200, rotated.text
    refreshed = OAuthTokenStore().verify_access(rotated.json()["access_token"], RESOURCE)
    assert refreshed is not None
    assert refreshed.source_token_id == rec.id
    assert refreshed.allowed_projects == ["alpha"]
    assert refreshed.workspace_access == "selected"
    assert refreshed.allowed_workspaces == ["alpha"]
    assert refreshed.allowed_tag_slugs == ["work"]
    assert refreshed.scope_acl is True

    # Existing OAuth credentials revalidate the live source token's current ACL.
    TokenStore().update(
        rec.id, workspace_access="selected", allowed_workspaces=["beta"], scope_acl=False
    )
    live_identity, live_error = _resolve_identity(tokens["access_token"])
    assert live_error is None and live_identity is not None
    assert live_identity.allowed_workspaces == ["beta"]
    assert live_identity.scope_acl is False


def _client_id_for(tokens: dict) -> str:
    token = OAuthTokenStore().verify_access(tokens["access_token"], RESOURCE)
    assert token is not None
    return token.client_id


def test_password_oauth_uses_live_user_access_and_matches_mcp_owner(client) -> None:
    from types import SimpleNamespace

    from memory_mcp.access import memory_owner
    from memory_mcp.web.users import UserStore

    users = UserStore()
    users.create(
        username="alice", password="alice-pw", role="editor",
        permissions=["tag:manage"], workspace_access="selected",
        allowed_workspaces=["alpha"],
    )
    client_id = _register(client)
    verifier = secrets.token_urlsafe(48)
    code = _code(
        client, client_id, verifier, username="alice", password="alice-pw"
    )
    tokens = _token(client, client_id, code, verifier)
    identity, err = _resolve_identity(tokens["access_token"])

    assert err is None and identity is not None
    assert identity.kind == "oauth"
    assert identity.workspace_access == "selected"
    assert identity.allowed_workspaces == ["alpha"]
    assert identity.permissions == ["tag:manage"]
    assert identity.owner_key == "oauth:alice"
    assert memory_owner(identity) == "oauth:alice"
    assert app_mod._actor_owner(SimpleNamespace(state=SimpleNamespace(auth=identity))) == memory_owner(identity)

    me = client.get(
        "/api/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    ).json()
    assert me["authenticated"] is True
    assert me["kind"] == "oauth" and me["role"] == "editor"
    assert me["workspace_access"] == "selected"
    assert me["allowed_workspaces"] == ["alpha"]
    assert me["capabilities"]["tag:manage"] is True
    assert me["capabilities"]["memory:write"] is True

    users.update("alice", role="viewer", allowed_workspaces=["beta"])
    live_identity, live_error = _resolve_identity(tokens["access_token"])
    assert live_error is None and live_identity is not None
    assert live_identity.allowed_workspaces == ["beta"]
    assert live_identity.scopes == ["memory:read"]
    assert live_identity.permissions == ["tag:manage"]


def test_password_oauth_management_scope_is_explicit_and_permission_gated(client) -> None:
    from memory_mcp.web.users import UserStore

    UserStore().create(username="tag-viewer", password="viewer-pw", role="viewer", permissions=["tag:manage"])
    client_id = _register(client, scope="memory:read tag:manage")
    verifier = secrets.token_urlsafe(48)
    code = _code(client, client_id, verifier, scope="memory:read tag:manage", username="tag-viewer", password="viewer-pw")
    tokens = _token(client, client_id, code, verifier)
    identity, err = _resolve_identity(tokens["access_token"])
    assert err is None and identity is not None
    assert identity.scopes == ["memory:read", "tag:manage"]

    UserStore().create(username="plain-viewer", password="plain-pw", role="viewer")
    denied_client = _register(client, scope="memory:read tag:manage")
    denied_verifier = secrets.token_urlsafe(48)
    denied_params = _authorize_params(denied_client, denied_verifier, scope="memory:read tag:manage")
    denied = client.post(
        "/oauth/authorize",
        data={**denied_params, "username": "plain-viewer", "password": "plain-pw"},
        follow_redirects=False,
    )
    assert denied.status_code == 302
    denied_code = urllib.parse.parse_qs(urllib.parse.urlsplit(denied.headers["location"]).query)["code"][0]
    denied_tokens = _token(client, denied_client, denied_code, denied_verifier)
    denied_identity, denied_error = _resolve_identity(denied_tokens["access_token"])
    assert denied_error is None and denied_identity is not None
    assert denied_identity.scopes == ["memory:read"]


def test_for_user_token_oauth_does_not_inherit_user_role(client) -> None:
    from memory_mcp.web.api_tokens import TokenStore
    from memory_mcp.web.users import UserStore

    UserStore().create(username="viewer", password="viewer-pw", role="viewer")
    rec, plaintext = TokenStore().create(
        name="independent", scopes=["memory:read", "memory:write"],
        for_user="viewer", created_by="viewer",
    )
    tokens = _oauth_access_token(client, plaintext)
    identity, err = _resolve_identity(tokens["access_token"])
    assert err is None and identity is not None
    assert identity.token_id == rec.id
    assert identity.scopes == ["memory:read", "memory:write"]


def test_revoked_source_token_invalidates_oauth_access(client) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    ts = TokenStore()
    rec, plaintext = ts.create(
        name="revocable",
        scopes=["memory:read"],
        memory_access="own",
        created_by=ADMIN_USER,
    )
    tokens = _oauth_access_token(client, plaintext, scope="memory:read")
    assert _resolve_identity(tokens["access_token"])[1] is None

    ts.revoke(rec.id)
    identity, err = _resolve_identity(tokens["access_token"])
    assert identity is None
    assert err == "unauthorized"

    response = client.post(
        "/api/mcp/",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert response.status_code == 401


def test_expired_source_token_invalidates_oauth_access(client) -> None:
    from memory_mcp.web.api_tokens import TokenStore

    ts = TokenStore()
    rec, plaintext = ts.create(
        name="expiring",
        scopes=["memory:read"],
        memory_access="own",
        expires_in_days=1,
        created_by=ADMIN_USER,
    )
    tokens = _oauth_access_token(client, plaintext, scope="memory:read")
    ts.update(rec.id, expires_at=1)

    identity, err = _resolve_identity(tokens["access_token"])
    assert identity is None
    assert err == "unauthorized"


def test_oauth_store_migrates_legacy_schema(tmp_path) -> None:
    """A pre-grant-columns oauth.db imports with default grants, then is renamed."""
    import sqlite3
    import time

    path = tmp_path / "oauth.db"
    access = "moa_legacy-access"
    with sqlite3.connect(path) as conn:
        conn.execute(
            """CREATE TABLE oauth_tokens (
              token_hash TEXT PRIMARY KEY, family_id TEXT NOT NULL,
              kind TEXT NOT NULL, subject TEXT NOT NULL, client_id TEXT NOT NULL,
              scopes TEXT NOT NULL, resource TEXT NOT NULL,
              expires_at INTEGER NOT NULL, revoked_at INTEGER,
              created_at INTEGER NOT NULL, last_used_at INTEGER
            )"""
        )
        conn.execute(
            "INSERT INTO oauth_tokens VALUES (?,?,?,?,?,?,?,?,NULL,?,NULL)",
            (
                __import__("hashlib").sha256(access.encode()).hexdigest(),
                "fam1", "access", "alice", "mcpc_x", '["memory:read"]', RESOURCE,
                int(time.time()) + 600, int(time.time()),
            ),
        )
    store = OAuthTokenStore()
    tok = store.verify_access(access, RESOURCE)
    assert tok is not None
    assert tok.memory_access == "all"
    assert tok.allowed_projects == [] and tok.source_token_id is None
    assert not path.exists()
    assert (tmp_path / "oauth.db.migrated-to-mongo").is_file()


def test_oauth_registration_is_throttled_per_ip(client, monkeypatch) -> None:
    monkeypatch.setattr(oauth_mod, "REGISTER_LIMIT", 2)
    payload = {
        "client_name": "throttle-client",
        "redirect_uris": [REDIRECT],
        "scope": "memory:read",
    }
    assert client.post("/oauth/register", json=payload).status_code == 201
    assert client.post("/oauth/register", json=payload).status_code == 201
    r = client.post("/oauth/register", json=payload)
    assert r.status_code == 429
    assert r.json()["error"] == "too_many_requests"
    assert "Retry-After" in r.headers


def test_stale_client_sweep_removes_only_dead_registrations(client) -> None:
    from memory_mcp.web.oauth_store import STALE_CLIENT_MAX_AGE_SEC, OAuthTokenStore

    store = OAuthTokenStore()

    # Old, never-used client -> swept.
    dead = store.register_client("dead", [REDIRECT], ["memory:read"])
    # Old client with issued tokens -> survives.
    used = store.register_client("used", [REDIRECT], ["memory:read"])
    verifier = secrets.token_urlsafe(48)
    _token(client, used.client_id, _code(client, used.client_id, verifier), verifier)
    # Fresh, never-used client -> survives (age guard).
    fresh = store.register_client("fresh", [REDIRECT], ["memory:read"])

    store._clients().update_many(  # noqa: SLF001 - test-only backdate
        {"_id": {"$in": [dead.client_id, used.client_id]}},
        {"$set": {"created_at": int(__import__("time").time()) - STALE_CLIENT_MAX_AGE_SEC - 1}},
    )

    removed = store.sweep_stale_clients()
    assert removed == 1
    assert store.get_client(dead.client_id) is None
    assert store.get_client(used.client_id) is not None
    assert store.get_client(fresh.client_id) is not None


def test_token_lockout_trips_and_isolates_by_pair(client) -> None:
    """10 consecutive invalid-grant token requests lock the (IP, client_id)
    pair; other client_ids at the same IP and same client_id from a different
    IP are unaffected."""
    from memory_mcp.web import oauth as oauth_mod

    client_id = _register(client)
    bad = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": "mor_not-a-real-token",
    }
    for _ in range(oauth_mod.TOKEN_FAILURE_LIMIT - 1):
        r = client.post("/oauth/token", data=bad)
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # 10th failure trips the lockout -> 429 with Retry-After
    r = client.post("/oauth/token", data=bad)
    assert r.status_code == 429, r.text
    assert "Retry-After" in r.headers
    # Further requests from the same pair are locked even with valid-shaped data
    assert client.post("/oauth/token", data=bad).status_code == 429

    # A different client_id from the same test-client IP is not locked
    other = _register(client)
    r = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "client_id": other, "refresh_token": "mor_nope"},
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_token_lockout_resets_on_success(client) -> None:
    """A successful token issuance clears the failure counter for the pair."""
    from memory_mcp.web import oauth as oauth_mod

    client_id = _register(client)
    for _ in range(oauth_mod.TOKEN_FAILURE_LIMIT - 1):
        client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": "mor_x"},
        )
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, client_id, _code(client, client_id, verifier), verifier)
    assert tokens["refresh_token"]

    # Counter reset: another batch of failures below the limit stays 400, not 429
    for _ in range(oauth_mod.TOKEN_FAILURE_LIMIT - 2):
        r = client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": "mor_y"},
        )
        assert r.status_code == 400


def test_token_lockout_never_blocks_authorize(client, monkeypatch) -> None:
    """A locked token-endpoint pair (attacker IP) doesn't stop a human at a
    different IP from completing authorize + code exchange on the same client."""
    from memory_mcp.web import oauth as oauth_mod

    client_id = _register(client)
    monkeypatch.setattr(oauth_mod, "client_ip_from_request", lambda req: "203.0.113.66")
    for _ in range(oauth_mod.TOKEN_FAILURE_LIMIT):
        client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": "mor_z"},
        )
    assert client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": "mor_z"},
    ).status_code == 429

    # Human logs in from their own IP: full code exchange succeeds
    monkeypatch.setattr(oauth_mod, "client_ip_from_request", lambda req: "198.51.100.9")
    verifier = secrets.token_urlsafe(48)
    tokens = _token(client, client_id, _code(client, client_id, verifier), verifier)
    assert tokens["access_token"]


@pytest.mark.parametrize("uri,allowed", [
    ("https://claude.ai/api/mcp/auth_callback", True),
    ("https://chatgpt.com/connector_platform_oauth_redirect", True),
    ("https://chatgpt.com/connector/oauth/abc_123-X", True),
    ("https://claude.ai/other", False),
    ("https://claude.ai/api/mcp/auth_callback?next=x", False),
    ("https://claude.ai.evil.example/api/mcp/auth_callback", False),
    ("https://chatgpt.com/connector/oauth/a/b", False),
    ("https://chatgpt.com/connector/oauth/", False),
    ("http://chatgpt.com/connector_platform_oauth_redirect", False),
])
def test_hosted_assistant_callbacks(client, uri, allowed) -> None:
    response = client.post(
        "/oauth/register", json={"client_name": "assistant", "redirect_uris": [uri]}
    )
    assert response.status_code == (201 if allowed else 400), response.text


@pytest.mark.parametrize("uri", [
    "https://claude.ai/api/mcp/auth_callback",
    "https://chatgpt.com/connector/oauth/cb1",
])
def test_hosted_assistant_full_flow(client, uri) -> None:
    """Register, sign in, exchange, then call MCP at the advertised URL."""
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["authorization_response_iss_parameter_supported"] is True
    client_id = _register(client, redirect=uri)
    verifier = secrets.token_urlsafe(48)
    params = {**_authorize_params(client_id, verifier), "redirect_uri": uri}
    page = client.get("/oauth/authorize", params=params)
    assert urllib.parse.urlsplit(uri).hostname in page.text
    assert page.headers["x-frame-options"] == "DENY"
    # Denying must identify the issuer too (RFC 9207).
    assert "error=access_denied" in page.text
    assert "iss=" + urllib.parse.quote_plus(BASE) in page.text

    done = client.post(
        "/oauth/authorize",
        data={**params, "username": ADMIN_USER, "password": os.environ["MEMORY_ADMIN_PASSWORD"]},
        follow_redirects=False,
    )
    assert done.status_code == 302, done.text
    assert done.headers["location"].startswith(uri + "?")
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(done.headers["location"]).query))
    assert query["iss"] == meta["issuer"]
    assert query["state"] == "s1"

    issued = client.post("/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": query["code"],
        "redirect_uri": uri, "code_verifier": verifier, "resource": RESOURCE,
    })
    assert issued.status_code == 200, issued.text

    # The exact advertised resource URL answers without a redirect.
    response = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}},
        headers={
            "Authorization": "Bearer " + issued.json()["access_token"],
            "Accept": "application/json, text/event-stream",
            "Host": "127.0.0.1:8787",
        },
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["serverInfo"]


def test_loopback_redirect_ignores_port_only(client) -> None:
    client_id = _register(client, redirect="http://localhost:3118/callback")
    params = _authorize_params(client_id, secrets.token_urlsafe(48))
    for uri, status in (
        ("http://localhost:59999/callback", 200),
        ("http://localhost/callback", 200),
        ("http://localhost:59999/other", 400),
        ("http://127.0.0.1:3118/callback", 400),
        ("http://localhost:bad/callback", 400),
        ("https://evil.example/callback", 400),
    ):
        response = client.get("/oauth/authorize", params={**params, "redirect_uri": uri})
        assert response.status_code == status, uri


def test_invalid_authorize_is_readable_in_a_browser(client) -> None:
    page = client.get("/oauth/authorize", headers={"Accept": "text/html"})
    assert page.status_code == 400
    assert "no longer valid" in page.text
    assert client.get("/oauth/authorize").json()["error"] == "invalid_request"
