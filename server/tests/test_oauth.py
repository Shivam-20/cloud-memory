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
    with TestClient(app_mod.app) as test_client:
        yield test_client
    auth_mod.reset_login_limiter_for_tests()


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


def _code(client, client_id, verifier, scope="memory:read memory:write", password: Optional[str] = None):
    params = _authorize_params(client_id, verifier, scope)
    password = password or os.environ["MEMORY_ADMIN_PASSWORD"]
    page = client.get("/oauth/authorize", params=params)
    assert page.status_code == 200, page.text
    assert "Sign in to memory" in page.text
    response = client.post(
        "/oauth/authorize",
        data={**params, "username": ADMIN_USER, "password": password},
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
