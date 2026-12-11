# Remote MCP + built-in OAuth sign-in — implementation plan

**Branch:** `feature/mcp-oauth-tools` · **Date:** 2026-11-25 · **Status:** implemented on this branch; full test suite green (no commit or deploy yet)

## Goal

Make the ten existing `memory_*` MCP tools usable from Claude Code and any MCP-over-HTTP client with a browser sign-in, instead of making the user copy a Bearer API token into each client config. The authorization server is built into this service and reuses the existing user accounts.

### In scope
- Built-in OAuth 2.1 authorization server (AS) co-located with the hosted web app.
- OAuth access tokens accepted by `POST /api/mcp/` and the HTTP API.
- The current tools only: `memory_store`, `memory_search`, `memory_get`, `memory_download`, `memory_update`, `memory_delete`, `memory_archive`, `memory_unarchive`, `memory_list`, `memory_stats`.
- Discovery, consent, client registration, docs, tests, deploy config.

### Out of scope
- External IdP / OIDC federation (Google, GitHub). Can be a follow-up.
- New MCP tool semantics, management tools (tokens/users/webhooks), stdio changes.
- Changes to Mongo/R2 storage or the API token system. Both auth methods coexist.

## Current state (verified in this checkout, `518cc9d`)

- `server/memory_mcp/web/app.py:200-201` mounts the remote MCP Streamable HTTP app at `/api/mcp`; it is stateless, JSON-response, with DNS-rebinding host protection.
- `auth_middleware` (`app.py:271-335`) gates all `/api/*`; `/api/mcp` needs `memory:read`, and `auth.mcp_tool_scope()` escalates a `tools/call` body to `memory:write` / `memory:delete` (including batches) — `web/auth.py:221-286`.
- Bearer tokens are `mem_<id>_<secret>` verified by `TokenStore.verify()`; `resolve_identity()` (`auth.py:289-333`) also accepts an admin/user session cookie.
- Users and roles already exist in `web/users.py`: SQLite PBKDF2 accounts, roles `viewer` / `editor` / `admin` mapped to scope sets in `ROLE_SCOPES`.
- There is no OAuth code in the repo (grep for `oauth`, `PKCE`, `well-known` in `server/**/*.py` returns nothing).
- Public docs endpoints already exist (`/api/guide`, `/api/skill-prompt`, `/api/skill-pack.zip`).

## Protocol decisions (locked for this branch)

Based on the MCP authorization spec 2025-11-25 and Claude Code's remote MCP docs (sources at the end):

1. This service is the **resource** (`<base>/api/mcp`) and also the **authorization server**. MCP server MUST serve RFC 9728 Protected Resource Metadata; an unauthenticated MCP request MUST return `401` with `WWW-Authenticate: Bearer realm="memory", resource_metadata="<base>/.well-known/oauth-protected-resource", scope="memory:read memory:write memory:delete"`.
2. AS MUST publish RFC 8414 metadata at `/.well-known/oauth-authorization-server`. OIDC discovery is not needed for this branch.
3. Authorization code + PKCE `S256` only. No implicit, password, or client-credentials grant. Refresh tokens rotate on use.
4. Client registration: implement RFC 7591 dynamic client registration (`POST /oauth/register`) for public clients with loopback or pre-approved HTTPS redirect URIs. Add `client_id_metadata_document_supported: true` (CIMD) in a later increment if the target Claude Code build asks for it; do not block on it for P1.
5. Access and refresh tokens are opaque strings, stored only as SHA-256 hashes. Access token prefix: `moa_` so middleware can distinguish them from `mem_` API tokens. Tokens are audience-bound to the MCP resource URL; a token for another resource is rejected (no token passthrough).
6. Requested memory scopes are intersected with the signed-in user's role ceiling. `workspace:manage` and `tag:manage` are supported only as opt-in scopes: password flows may receive them only from explicit live user permissions, and API-token flows are intersected with the live source token scopes. Dynamic-client defaults remain `memory:read memory:write memory:delete`; management scopes require `memory:read`, do not imply `memory:write`, and never grant admin config/token routes.
7. OAuth tokens keep memory visibility separate from API tokens: a non-admin OAuth token is scoped to `oauth:<username>` as its memory owner; admin OAuth tokens see all memories. Extend `AuthIdentity` with a `subject` / `owner_key` rather than reusing the API token id.
8. Stdio MCP stays unchanged: it reads local config, not OAuth tokens.

## New endpoints

All metadata and token endpoints are public (exempt from the `/api/*` middleware gate); authorisation is enforced inside the endpoints themselves.

| Method | Path | Purpose |
|---|---|---|
| GET | `/.well-known/oauth-protected-resource` | RFC 9728 metadata; also serve the path-qualified `/.well-known/oauth-protected-resource/api/mcp` |
| GET | `/.well-known/oauth-authorization-server` | RFC 8414 metadata (issuer, authorize/token/register URLs, scopes, PKCE, grant types) |
| POST | `/oauth/register` | RFC 7591 DCR; public clients, `none` token endpoint auth, loopback + allowlisted HTTPS redirects |
| GET | `/oauth/authorize` | Browser login (reuse `auth.verify()` + `UserStore`) then consent screen; requires PKCE challenge, state, exact redirect URI, resource check |
| POST | `/oauth/token` | `authorization_code` (code_verifier checked) and `refresh_token` (rotating) |
| POST | `/oauth/revoke` | Revoke access/refresh token by hash |
| GET | `/oauth/clients` | Admin-cookie only; list/delete registered clients (P3) |

`/.well-known/*` and `/oauth/*` are outside `/api`, so the current middleware does not gate them; add them to an explicit public-path set and audit every state-changing call.

## Data model (new SQLite file, same `~/.config/memory` directory, 0700 / 0600)

- `oauth_clients`: client_id, name, redirect_uris JSON, grant_types, scope allowlist, created_at, revoked_at.
- `oauth_codes`: code_hash, client_id, user, scopes, resource, redirect_uri, code_challenge, state, expires_at, used_at. Codes expire in 60 s and are single-use.
- `oauth_tokens`: token_hash, family_id, kind (access/refresh), subject, client_id, scopes, resource, expires_at, revoked_at, last_used_at.
- `oauth_consents`: user, client_id, scopes, updated_at — so repeat sign-ins do not show consent every time.
- Reuse `web/audit.py` for `oauth.*` events (authorize, token_issued, token_revoked, denied).

No plaintext token or authorization code is persisted. No secrets in logs or error messages.

## Code layout

- `server/memory_mcp/web/oauth.py` — metadata builders, PKCE helpers, authorize/token/revoke handlers, scope mapping.
- `server/memory_mcp/web/oauth_store.py` — SQLite store with the tables above.
- `server/memory_mcp/web/static/oauth-consent.html` (or server-rendered template) — minimal login + consent UI.
- `web/auth.py` — `resolve_identity()` tries `mem_*` first, then `OAuthTokenStore.verify_access()`; return `AuthIdentity(kind="oauth", ...)` with the user's role scopes and `owner_key`. Emit the OAuth challenge on 401 for `/api/mcp*`.
- `web/app.py` — mount/oauth router, extend public paths, leave existing `mcp_tool_scope()` escalation unchanged so write/delete tool calls still need the matching OAuth scope.
- `server/tests/test_oauth_*.py` — new tests; keep existing API-token and MCP tests green.

## Phases and acceptance criteria

### P0 — Discovery and 401 challenge (no tokens yet)
- Add both metadata endpoints and the `WWW-Authenticate` header on `/api/mcp*` 401s.
- **Accept:** `GET /.well-known/oauth-protected-resource` returns `authorization_servers` and `resource`; `GET /.well-known/oauth-authorization-server` returns `authorization_endpoint`, `token_endpoint`, `code_challenge_methods_supported: ["S256"]`. An unauthenticated MCP POST gets 401 with the header above.
- **Verify:** `pytest server/tests/test_oauth_metadata.py -q`; `curl -i -X POST https://llmcontext.duckdns.org/api/mcp/ ...` (staging) shows the header.

### P1 — OAuth flow and token issuance
- DCR, login/consent page, authorization code with PKCE, token endpoint, refresh rotation, revoke, SQLite stores.
- **Accept:** a scripted flow obtains an access token; a reused code, wrong `code_verifier`, mismatched `redirect_uri`, or wrong `resource` is rejected; refresh rotates and old refresh is invalid; a disabled user cannot get a token.
- **Verify:** `pytest server/tests/test_oauth_flow.py -q`.

### P2 — MCP and API enforcement
- Middleware verifies `moa_*` tokens, maps role → scopes, applies owner visibility; write/delete tool escalation still enforced.
- **Accept:** `initialize` + `tools/list` work with a read-scoped OAuth token; `memory_store` with `viewer` → 403, `editor` → 200; a token issued for a different resource → 401; admin-cookie routes still reject OAuth tokens.
- **Verify:** `pytest server/tests/test_oauth_mcp.py -q` plus the existing `test_api_tokens.py`, `test_auth_hardening.py`, `test_web_api.py`.

### P3 — Client onboarding and docs
- Update `README.md`, `references/api-tokens.md`, `references/mcp-registration.md`, `references/security.md`, `references/roadmap.md`, `/api/guide` and `/api/skill-prompt` text. Add env vars to `.env.example` and deploy notes.
- **Accept:** a clean Claude Code install can add and sign in to the server; docs describe both Bearer tokens and OAuth login without claiming external IdP support.
- **Verify:** on a machine with Claude Code:
  `claude mcp add --transport http memory https://llmcontext.duckdns.org/api/mcp/`
  then `/mcp` → browser sign-in → `tools/list` shows all ten tools. Observe the login in the audit log.

## Config and deployment

- New env vars (all optional, with safe defaults): `MEMORY_OAUTH_ISSUER` (defaults to `MEMORY_PUBLIC_BASE_URL`), `MEMORY_OAUTH_ACCESS_TTL` (3600s), `MEMORY_OAUTH_REFRESH_TTL` (30d), `MEMORY_OAUTH_CODE_TTL` (60s), `MEMORY_OAUTH_ALLOWED_REDIRECT_ORIGINS` (HTTPS origins for non-loopback clients).
- Token endpoint must be HTTPS; loopback (`localhost`, `127.0.0.1`, `::1`) is the only HTTP exception, matching Claude Code's own restriction. Existing Caddy TLS terminus at `llmcontext.duckdns.org` already covers the hosted case; only the systemd unit env needs the new variables.
- No Mongo migration. New SQLite file is created lazily with the existing `config_dir()` helpers.

## Risks and open points

- Client registration support varies by client version. Confirm the installed Claude Code build uses DCR before committing to it as the only path; CIMD is the fallback if it is required.
- Multi-user memory visibility (`oauth:<username>` owner) is a new semantic; keep it isolated from API-token ownership and cover it with tests.
- Consent screen copy and the `resource` value must match exactly what discovery advertises, or clients will reject the token.
- No deploy has been made yet; the hosted service still runs the previous build.

## Verification observed (2026-11-25, on this branch)

- Local venv `server/.venv`, full suite: 340 tests collected, green (11 skipped by existing markers).
- Real uvicorn instance on loopback: discovery endpoints 200, unauthenticated MCP POST 401 with the OAuth challenge, full DCR + PKCE + token flow, then MCP `initialize` and `tools/list` returned all ten tools with the OAuth token.
- Real Claude Code CLI: `claude mcp add --transport http memory http://127.0.0.1:8899/api/mcp/` then `claude mcp login --no-browser memory` completed the built-in sign-in; `claude mcp list` reported `✔ Connected`. That temporary config and server were removed afterwards.
- Not deployed to `llmcontext.duckdns.org`; no commit or push made.

## Sources

- MCP authorization spec 2025-11-25: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization
- MCP client registration (draft): https://modelcontextprotocol.io/specification/draft/basic/authorization/client-registration
- Claude Code remote MCP / OAuth: https://code.claude.com/docs/en/mcp-servers
