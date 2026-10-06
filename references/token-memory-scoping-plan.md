# Token Memory Scoping + Token-based UI Login — Feature Plan

**Status: shipped.** The sections below are the original plan. As-built
corrections (these win over the draft defaults):

- `memory_access` defaults to **`own`**
  (`DEFAULT_MEMORY_ACCESS` in `server/memory_mcp/web/api_tokens.py`).
- Pre-ownership memories keep **`owner = null`**. Visible to admin and `all`
  tokens; invisible to own-only tokens. Existing docs were left unstamped.
- Token-based UI login (Bearer in `localStorage`) and the Tokens-tab
  `memory_access` selector are in production.

## Goal

When generating an API token, let the admin choose how much memory that token
can see, and let tokens log into the web UI directly.

Three capabilities:

1. **Own-memory-only tokens** — a token that can read/write only the memories
   it (or its owner) created, and never sees memories created by other tokens.
2. **All-memory tokens** — a token that can see every memory (current behavior).
3. **Token-based UI login** — authenticate to the web UI with a bearer token;
   the UI shows only what that token is allowed to see. Admin (cookie session)
   always sees everything and controls token scopes.

## Baseline (pre-implementation)

- Tokens: `api_tokens.py` / SQLite `tokens.db`. Scopes are
  `memory:read`, `memory:write`, `memory:delete`, `admin`.
- `AuthIdentity` carries `kind` (`admin` | `token`), `name`, `scopes`,
  `token_id`. `has_scope()` returns `True` for admin, else membership.
- Memories (`schema.py` / `store.py`) have **no ownership field** — there is
  nothing today to key "own" off of.
- UI login is admin password + cookie only (`/api/login`).

## Part A — Memory ownership

Add an `owner` field to the memory shape:

- `schema.build_index_doc(...)` — include `owner` (string).
- `schema.FRONTMATTER_KEYS` — add `"owner"` so it round-trips in `.md`.
- `schema.public_view(...)` — passes through automatically.

Ownership rules:

- Token-created memories: `owner = token_id`.
- Admin-created memories: `owner = "admin"` (or the actor `name`).
- Existing memories: **as shipped they keep `owner = null`** (no backfill to
  `"admin"`). Visible to admin/`all` tokens; invisible to own-only tokens
  unless re-assigned.

## Part B — Token visibility scope

Add a single new field on the token: `memory_access: "all" | "own"`.

- `"all"` — token can read/write/delete every memory (subject to existing
  read/write/delete scopes).
- `"own"` — token is restricted to memories where `owner == token_id`.
  **Shipped default.** The draft below said `"all"`; code uses `"own"`.

This is orthogonal to the existing scopes (read/write/delete). A token can be
`own + read_write`, `all + full_memory`, etc.

Storage/migration:

- Add `memory_access` column to `api_tokens` with default `"own"` (SQLite
  `ALTER TABLE ... ADD COLUMN` guarded by a schema check, or a fresh default in
  `CREATE TABLE` plus a lightweight migration).
- `TokenRecord` and `to_public_dict()` expose `memory_access`.

## Part C — Enforcement

In `AuthIdentity`, add a helper that returns the effective owner filter:

- Admin → no filter (sees everything).
- Token with `memory_access == "all"` → no filter.
- Token with `memory_access == "own"` → filter `owner == token_id`.

Apply it in the store methods that list/search:

- `store.list(...)`, `store.search(...)`, `store.count(...)`, `store.stats(...)`
  gain an optional `owner` (or `owner_id`) argument folded into `_build_filter`.
- `store.get(...)` / `store.download(...)` — reject access when an own-only
  token requests a memory it does not own (404/403).
- `store.update(...)` / `store.delete(...)` — same ownership guard for write
  paths when the caller is an own-only token.

The web layer passes the resolved owner filter from the request identity into
the store calls. Admin and "all" tokens pass `None`.

## Part D — Token-based UI login

Allow a bearer token to authenticate the web UI (not just admin cookie):

- `resolve_identity` already handles `Authorization: Bearer mem_...`; extend the
  frontend to store a token (localStorage) and send it as the `Authorization`
  header on API calls.
- The memories UI is rendered from the same API, so an own-only token
  automatically sees only its own memories.
- Keep the admin cookie login as-is; a token login is a separate, lighter path.
- Optional: `POST /api/login` accepts an `authorization` bearer header and
  returns a short-lived UI session, but the simpler approach is to send the
  bearer token directly on every request.

## Part E — Admin control

- Admin cookie session: unchanged, always sees all memories and all tokens.
- Token creation UI/API: add the `memory_access` selector (`all` / `own`).
- Admin can edit a token's `memory_access` later via the existing PATCH route.

## API / UI changes summary

- `POST /api/tokens` body: add `memory_access: "all" | "own"` (default `"own"`).
- `PATCH /api/tokens/{id}`: allow updating `memory_access`.
- `GET /api/tokens`: include `memory_access` in each token's public dict.
- Token creation UI: add the all/own selector.
- Login UI: add a "token" sign-in mode.
- Memory list/search: no UI change needed — backend filters drive what's shown.

## Audit / webhooks

- `token.create` / `token.update` audit details include `memory_access`.
- Optional `memory.access_denied` audit when an own-only token is blocked.

## Out of scope (not required)

- Per-memory sharing between arbitrary tokens.
- Multi-user account system (still single admin + many tokens).
- Per-token read vs write on "own" (reuse existing read/write/delete scopes).

## Implementation order + tests

1. **Schema** — `owner` field + frontmatter round-trip (`tests/test_store.py`).
2. **Token store** — `memory_access` field + migration (`tests/test_api_tokens.py`).
3. **Store filtering** — `owner` arg + ownership guards (mongomock tests).
4. **Auth/middleware** — resolve owner filter from `AuthIdentity`.
5. **API** — token create/update/list + memory endpoints (`tests/test_web_api.py`).
6. **UI** — token login + memory_access selector.
