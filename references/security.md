# Security notes

The memory skill handles credentials (Mongo URI, R2 keys) and stores whatever
content agents write. Read this before deploying it shared or on a server.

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
- Logged: successful/failed admin logins, logouts, and memory + API-token
  mutations (store/update/delete/bulk-delete, token create/update/revoke/delete).
  Reads and searches are **not** logged by default.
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

- Secrets are stored as SHA-256 hashes in `~/.config/memory/tokens.db` (0600).
- Plaintext is shown **once** at create time.
- Scopes: `memory:read`, `memory:write`, `memory:delete` (config stays admin-cookie-only).
- Optional per-token IP/CIDR allowlist; set `MEMORY_TRUST_PROXY=1` only behind a
  trusted reverse proxy so `X-Forwarded-For` is honoured.
- Revoke immediately if a token leaks; prefer expiry for LLM keys.

## Hosted web UI hardening

When exposing the web UI (`memory ui --host 0.0.0.0`) or via a reverse proxy:

- **Public bind requires auth.** `python -m memory_mcp.web.run --host 0.0.0.0`
  refuses to start unless `MEMORY_ADMIN_PASSWORD` is set (see
  `web/run.py::assert_bind_allowed`). A raw `uvicorn` invocation bypasses that
  guard, so always set the password anyway.
- **Bind policy:** bind `127.0.0.1` for local-only use. Bind a public interface
  only behind a firewall + reverse proxy that terminates TLS.
- **Reverse proxy:** set `MEMORY_TRUST_PROXY=1` **only** behind a proxy you
  control. `X-Forwarded-Host` / `X-Forwarded-Proto` are honoured only when it
  is set, so a spoofed header cannot redirect generated links to an attacker's
  origin. `MEMORY_PUBLIC_BASE_URL` overrides both.
- **Docs / OpenAPI:** by default `/docs`, `/redoc`, and `/openapi.json` require
  auth when `MEMORY_ADMIN_PASSWORD` is set. Set `MEMORY_PUBLIC_DOCS=1` to serve
  them to unauthenticated users (API-first public docs).
- **Session secret:** sessions are HMAC-signed; the signing key is derived from
  `MEMORY_ADMIN_PASSWORD`. Use a long, random password (32+ chars) and keep it
  secret — it is the pepper for the session cookie. Rotate it by changing the
  password.
- **Login rate limiting:** failed logins are tracked per IP (5 failures in 15
  minutes → HTTP 429). This is in-memory and resets on restart.
- **Search regex fallback:** backends without `$text` (e.g. mongomock) fall
  back to a case-insensitive regex scan. The query is `re.escape`d and capped
  at 200 chars so a hostile query cannot inject a catastrophic regex.
- **Memory ids:** explicit ids must match `^[A-Za-z0-9_-]{1,64}$` and be
  unique; duplicates and malformed ids are rejected with a `StoreError`.
- **Config read auditing:** reading `/api/config/raw` writes an audit event
  (`config.raw_read`) so secret-bearing form prefills are traceable.

## Threat model summary

- **Credential theft from disk:** mitigated by 0600 perms; raise by using an
  encrypted home / secrets manager.
- **Credential leak via process list:** avoid by preferring the credential
  store / config file over env vars on shared machines.
- **Unintended public exposure:** mitigated by private-bucket default; do not
  set `R2_PUBLIC_BASE` casually.
- **Cross-tenant leakage:** not solved by `scope`; use separate backends per
  tenant.
- **Injection via stored content:** content is rendered as data (markdown), not
  executed. Downstream consumers should still sanitise before rendering in HTML.
