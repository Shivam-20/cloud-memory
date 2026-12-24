# Security notes

The memory skill handles credentials (Mongo URI, R2 keys) and stores whatever
content agents write. Read this before deploying it shared or on a server.

## Hosted bind policy

- Open mode (no `MEMORY_ADMIN_PASSWORD`) is **localhost-only**.
- Binding `0.0.0.0` (or any non-loopback host) without
  `MEMORY_ADMIN_PASSWORD` is refused by `python -m memory_mcp.web.run`.
- A raw `uvicorn` command does **not** call that guard — still set the
  password before exposing the process.
- Required on a public host:

      MEMORY_ADMIN_PASSWORD=…          # enables auth; required for 0.0.0.0
      MEMORY_ADMIN_USERNAME=admin
      MEMORY_SESSION_SECRET=…          # random 32+ chars; peppers session HMAC
      MEMORY_PUBLIC_BASE_URL=https://example.com

## Trust proxy

- `X-Forwarded-For`, `X-Forwarded-Host`, and `X-Forwarded-Proto` are ignored
  unless `MEMORY_TRUST_PROXY=1`.
- Set that flag **only** behind the real reverse proxy. Otherwise a client can
  spoof the source IP (login rate-limit, token IP allowlists) and the public
  base URL used in skill prompts.

## Public docs

- When auth is enabled, `/docs`, `/redoc`, and `/openapi.json` require a
  session (or Bearer token) unless `MEMORY_PUBLIC_DOCS=1`.
- `/api/guide`, `/api/skill-prompt`, and `/api/skill-pack.zip` follow the same
  flag via `OPTIONAL_PUBLIC_API_PATHS`.
- Leave `MEMORY_PUBLIC_DOCS` unset on a public host.

## Login rate limit

- Failed logins are counted per client IP.
- After **5** failures in **15 minutes**, `/api/login` returns **429**.
- A wrong password returns **401** (`{"ok": false, "error": …}`), not 200.

## Shared throttles and metrics (multi-process)

When MongoDB is configured, throttle and metric state is shared across every
server process/instance that points at the same database:

| State | Collection | Retention |
| --- | --- | --- |
| API rate limit (`MEMORY_RATE_LIMIT_PER_MIN`) | `http_rate_limits` | TTL index, expires shortly after each minute bucket |
| Login failures (5 / 15 min) and signup attempts (5 / 15 min) | `auth_throttles` | TTL index, expires after the window |
| `/metrics` and `/api/metrics` counters/histograms | `http_metrics` | Durable; labels bounded to route templates (`{id}`), fixed methods/statuses |

- The API limiter uses fixed UTC-aligned 60-second buckets with atomic
  conditional updates (not a rolling window), so the quota holds across workers.
- **Fail closed:** if Mongo is configured but unreachable, or the TTL indexes
  cannot be created, requests that need a throttle decision return **503**
  (`code: mongo_unavailable`) instead of being let through unmetered. Login and
  signup fail the same way. Operational response: restore Mongo connectivity
  (Atlas status, Network Access allowlist, credentials in `creds.db`); there is
  no switch to bypass limiting.
- Metric writes are best-effort: a Mongo write failure never fails a request,
  and scrapes fall back to the process-local counters if Mongo can't be read.
- Without Mongo (local dev/tests), all three stay in process memory and reset
  on restart.

## Session secret

- Session cookies are HMAC-signed with
  `sha256("memory-session:" + password + ":" + MEMORY_SESSION_SECRET)`.
- Set `MEMORY_SESSION_SECRET` to a random 32+ character value so rotating the
  admin password is not the only way to invalidate cookies, and so the
  password is not the sole signing material.

## Search regex fallback

- Primary search uses Mongo `$text`.
- When `$text` is unavailable (tests / mongomock), the fallback is a
  case-insensitive regex over content/title/tags.
- The query is `re.escape`d and capped at 200 characters so user input cannot
  become a ReDoS pattern.

## Credential storage

- The interactive `memory setup` writes backend credentials to
  `~/.config/memory/creds.db` (SQLite) and non-secret settings to
  `~/.config/memory/config.toml`.
  - Directory is created with mode **0700**; both files with **0600** (owner
    read/write only). On filesystems that don't support POSIX modes (some
    Windows/network mounts) the chmod is a no-op — store the files elsewhere
    (e.g. an encrypted volume) and point `MEMORY_CONFIG_DIR` at it.
- **Env vars override both files.** This is intentional for CI/containers, but
  means secrets may appear in process listings (`ps`) and shell history. Prefer
  the credential store / config file for interactive use; use a secrets manager
  in CI.
- `memory config show` **masks** secret values (`MONGODB_URI`,
  `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`). Never paste raw values into
  issues, screenshots, or chat.
- `.gitignore` excludes `.env`, `config.toml`, `*.sqlite*`, and common secret
  filenames. Don't override this.

## Network access

- **MongoDB Atlas:** restrict the IP allowlist to the IPs you actually use
  (per-machine or a VPN egress). `0.0.0.0/0` is acceptable **only** for a
  throwaway test cluster; combine it with a strong DB password.
- **Cloudflare R2:** scope the API token to the specific bucket (or at least to
  Object Read & Write) rather than account-wide. Rotate the token if exposed.

## Bucket visibility

- The R2 bucket is **private** by default. Objects require signed requests.
- Presigned URLs (`memory download --url`) are bearer tokens — anyone with the
  URL can read that one object for `R2_PRESIGN_TTL` seconds. Keep the TTL
  short for sensitive content.
- Only set `R2_PUBLIC_BASE` (a public/custom domain on the bucket) if you want
  **all** memories publicly readable at stable URLs. This is rarely what you
  want for personal notes — leave it blank.

## What gets stored

- The skill stores **whatever an agent writes** via `memory_store`. Do not store
  secrets, credentials, PII, or sensitive source unless you've secured the
  backend accordingly. Treat the memory DB like any other shared notebook.
- `source` and `metadata` are freeform — be careful not to copy secrets into
  them either.
- Mongo `$text` indexes `content`, `tags`, and `title`. Everything indexed is
  searchable by anyone with DB access.

## Scope model (information boundaries)

| Scope | Intended visibility |
|---|---|
| `global` | all projects / agents on this backend (default; maximum recall) |
| `project` | scoped to one project id |
| `agent` | scoped to one agent/tool |
| `user` | scoped to one user |

These are **filters, not access control.** Anyone with DB credentials can query
any scope. If you need hard isolation between users/teams, use **separate**
Mongo databases + R2 buckets per tenant (separate configs) rather than relying
on the `scope` field.

## Backups

- R2 supports bucket-level versioning and replication — enable versioning in
  the Cloudflare dashboard if you want history/undo.
- For Mongo, use Atlas continuous backups (paid tiers) or periodic
  `mongodump`/Atlas export.

## Auditing

Each memory carries `agent` (which tool wrote it), `source`, and timestamps —
use these to trace provenance.

The **hosted web UI / HTTP API** writes a user-wise **audit trail** for the
last 30 days:

- Events are stored in the Mongo `audit_events` collection (same cluster as
  memories) with a **30-day TTL index** — old rows expire automatically.
- Logged: successful/failed admin logins, logouts, memory + API-token
  mutations, and reads of `/api/config/raw`.
  Reads and searches of memories are **not** logged by default.
- The actor is the resolved identity: the **admin session name** or the **API
  token name** (plus `token_id` snapshot). Renaming/revoking a token later does
  not rewrite history.
- `details` contains only small metadata (type, scope, truncated title, token
  name, counts). **Never** passwords, token secrets, or full memory bodies.
- Viewing audit events (`/api/audit*` / Audit tab) requires the **admin session
  cookie** — Bearer API tokens are always denied, even with an `admin` scope.
- Audit writes are best-effort: if Mongo is unavailable the primary flows
  still work; the Audit tab then shows a "not configured" state.

If you need an immutable/WORM export or read/search auditing, add it at the
application layer (out of scope for the built-in trail).

## HTTP API tokens (hosted UI)

When the web UI is exposed with `MEMORY_ADMIN_PASSWORD`, issue **Bearer API
tokens** for LLMs instead of sharing the admin password. See
`references/api-tokens.md`.

- Secrets are stored as PBKDF2-HMAC-SHA256 hashes (200k iterations, per-token
  random salt, optional server pepper via `MEMORY_TOKEN_PEPPER`) in the Mongo
  `api_tokens` collection. Legacy SHA-256 rows upgrade lazily on first
  successful verify. Anyone with Atlas write access to this database can mint
  or alter tokens, so Atlas users and Network Access are now the token-store
  boundary (keep `MEMORY_TOKEN_PEPPER` set so a database dump alone is not
  enough to brute-force secrets). Bearer checks fail closed when Mongo is
  unreachable.
- Plaintext is shown **once** at create time.
- Scopes: `memory:read`, `memory:write`, `memory:delete`, plus opt-in `workspace:manage` / `tag:manage` (each requires `memory:read` and neither implies `memory:write`; config stays admin-cookie-only). Organization routes also require `MEMORY_ORG_API=1`.
- Optional per-token IP/CIDR allowlist; set `MEMORY_TRUST_PROXY=1` only behind a
  trusted reverse proxy so `X-Forwarded-For` is honoured.
- Optional memory-scope ACL (`scope_acl`, default off) that enforces the memory
  `scope` field as an access boundary; admins and `memory_access: all` tokens
  are unaffected. Flip per token via `PATCH /api/tokens/{id}`.
- Revoke immediately if a token leaks; prefer expiry for LLM keys.

## Hosted web UI hardening

When exposing the web UI (`memory ui --host 0.0.0.0`) or via a reverse proxy:

- **Public bind requires auth.** `python -m memory_mcp.web.run --host 0.0.0.0`
  refuses to start unless `MEMORY_ADMIN_PASSWORD` is set (see
  `web/run.py::assert_bind_allowed`). A raw `uvicorn` invocation bypasses
  that check and the app cannot see the bind host — as a backstop, the auth
  middleware then denies non-loopback clients whenever the password is
  unset, so open mode stays localhost-only either way.
- **Bind policy:** bind `127.0.0.1` for local-only use. Bind a public interface
  only behind a firewall + reverse proxy that terminates TLS.
- **Reverse proxy:** set `MEMORY_TRUST_PROXY=1` **only** behind a proxy you
  control. `X-Forwarded-Host` / `X-Forwarded-Proto` are honoured only when it
  is set, so a spoofed header cannot redirect generated links to an attacker's
  origin. `MEMORY_PUBLIC_BASE_URL` overrides both.
- **Remote MCP hosts:** the MCP transport rejects unknown `Host` headers (HTTP
  421) to prevent DNS rebinding. Its allow-list is localhost, `testserver`, and
  `llmcontext.duckdns.org` by default. For another domain, set
  `MEMORY_MCP_ALLOWED_HOSTS=your.domain.com` (comma separated; a `:*` variant is
  added for bare names). The host in `MEMORY_PUBLIC_BASE_URL` is allowed
  automatically. Restart the server after changing either.
- **Docs / OpenAPI:** by default `/docs`, `/redoc`, and `/openapi.json` require
  auth when `MEMORY_ADMIN_PASSWORD` is set. Set `MEMORY_PUBLIC_DOCS=1` to serve
  them to unauthenticated users (API-first public docs).
- **Session secret:** sessions are HMAC-signed; the signing key is derived from
  `MEMORY_ADMIN_PASSWORD`. Use a long, random password (32+ chars) and keep it
  secret — it is the pepper for the session cookie. Rotate it by changing the
  password.
- **Login rate limiting:** failed logins are tracked per IP (5 failures in 15
  minutes → HTTP 429). With Mongo configured this is shared across processes
  and survives restarts (`auth_throttles`); see "Shared throttles and metrics".
- **Search regex fallback:** backends without `$text` (e.g. mongomock) fall
  back to a case-insensitive regex scan. The query is `re.escape`d and capped
  at 200 chars so a hostile query cannot inject a catastrophic regex.
- **Memory ids:** explicit ids must match `^[A-Za-z0-9_-]{1,64}$` and be
  unique; duplicates and malformed ids are rejected with a `StoreError`.
- **Config read auditing:** reading `/api/config/raw` writes an audit event
  (`config.raw_read`) so secret-bearing form prefills are traceable.

## Built-in OAuth for remote MCP

When the web UI is hosted with `MEMORY_ADMIN_PASSWORD`, MCP-over-HTTP clients
can sign in with a browser instead of a copied API token:

- Discovery: `GET /.well-known/oauth-protected-resource` and
  `GET /.well-known/oauth-authorization-server`. An unauthenticated MCP request
  gets `401` with a `WWW-Authenticate` header pointing at the metadata.
- Authorization code + PKCE `S256` only; DCR registers public clients
  (`POST /oauth/register`). Loopback HTTP redirects are allowed; HTTPS
  redirects must be same-origin, a published Claude or ChatGPT callback (exact
  URL, see `KNOWN_CLIENT_REDIRECTS`), or listed in
  `MEMORY_OAUTH_ALLOWED_REDIRECT_ORIGINS`. Loopback redirects ignore the port.
- Claude and ChatGPT: use `https://<host>/api/mcp` with no trailing slash, so it
  exactly matches the advertised `resource`. Authorization responses carry `iss`.
- Credentials reuse the existing admin/user accounts. Roles cap the scopes:
  `viewer` → read, `editor` → read/write/delete, `admin` → all memory scopes.
  OAuth tokens never grant admin config/token routes. Password sign-in uses
  role-derived access: non-admin tokens see only memories owned by
  `oauth:<username>`.
- Signing in with an API token carries that token's `memory_access` value and
  project/tag/memory-scope allowlists into the OAuth code and tokens. Every
  remote request revalidates the source token: revocation, expiry, or an IP
  allow-list mismatch invalidates the OAuth access token immediately. Refresh
  rotation preserves the same source link and restrictions.
- Codes expire in 60 s and are single-use. Tokens are opaque (`moa_…`), stored
  only as SHA-256 hashes in the Mongo `oauth_tokens` collection (codes in
  `oauth_codes`, both TTL-cleaned after expiry), bound to
  the MCP resource URL, and refresh tokens rotate on use. `POST /oauth/revoke`
  revokes them. OAuth tokens minted before restriction persistence was added
  have no source-token link and keep their previous role-derived semantics
  until they expire.

Set `MEMORY_PUBLIC_BASE_URL` to the HTTPS origin so issuer/resource values are
stable. Token endpoints must be HTTPS except on loopback.

## Threat model summary

- **Credential theft from disk:** mitigated by 0600 perms; raise by using an
  encrypted home / secrets manager.
- **Credential leak via process list:** avoid by preferring the credential
  store / config file over env vars on shared machines.
- **Unintended public exposure:** mitigated by private-bucket default and the
  bind guard; do not set `R2_PUBLIC_BASE` or `MEMORY_PUBLIC_DOCS=1` casually.
- **Forwarded-header spoofing:** mitigated by default-off `MEMORY_TRUST_PROXY`.
- **Cross-tenant leakage:** not solved by `scope`; use separate backends per
  tenant.
- **Injection via stored content:** content is rendered as data (markdown), not
  executed. Downstream consumers should still sanitise before rendering in HTML.
- **ReDoS via search:** regex fallback escapes the query and caps length.
