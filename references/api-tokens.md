# API tokens (LLM / machine access)

The hosted memory web UI can issue **Bearer API tokens** so LLMs and scripts
call the HTTP API without the admin password or browser session.

Admin login (cookie) is still used for Configure, connection tests, and token
management. Bearer tokens access memory and explicitly granted organization
management endpoints according to their independent scopes.

For MCP clients that support OAuth, no token is needed: sign in with a browser
and the client gets a scoped OAuth token automatically. See
`references/mcp-registration.md`. Bearer API tokens remain the option for
scripts and clients without OAuth support.

## Create a token

1. Sign in to the web UI as admin.
2. Open **API Tokens**.
3. Name the token (e.g. `claude-code`), pick a preset, optional expiry and IPs.
4. Click **Create token** and **copy the secret once** — it is never shown again.

Plaintext format:

```text
mem_tok_<id>_<secret>
```

Stored on the server: a salted PBKDF2 hash only, in the Mongo `api_tokens` collection (daily request counts in `token_usage`).

## Use from an LLM or script

```http
Authorization: Bearer mem_tok_…
```

Examples:

```bash
# Search / list (needs memory:read)
curl -sS -H "Authorization: Bearer $MEMORY_API_TOKEN" \
  "http://HOST:8080/api/memories?q=authentication&limit=10"

# Store (needs memory:write)
curl -sS -X POST -H "Authorization: Bearer $MEMORY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title":"Use JWT","type":"decision","content":"RS256 for APIs","tags":["auth"]}' \
  "http://HOST:8080/api/memories"

# Get one (memory:read)
curl -sS -H "Authorization: Bearer $MEMORY_API_TOKEN" \
  "http://HOST:8080/api/memories/<id>"

# Update (memory:write) — only provided fields change
curl -sS -X PATCH -H "Authorization: Bearer $MEMORY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title":"Use JWT (updated)","content":"RS256; access 15m"}' \
  "http://HOST:8080/api/memories/<id>"

# Delete (memory:delete)
curl -sS -X DELETE -H "Authorization: Bearer $MEMORY_API_TOKEN" \
  "http://HOST:8080/api/memories/<id>"

# Stats (memory:read)
curl -sS -H "Authorization: Bearer $MEMORY_API_TOKEN" \
  "http://HOST:8080/api/stats"
```

## Scopes (ACL)

| Scope | Endpoints |
|-------|-----------|
| `memory:read` | `GET /api/memories`, `GET /api/memories/{id}`, `GET /api/stats` |
| `memory:write` | `POST /api/memories`, `PATCH /api/memories/{id}` |
| `memory:delete` | `DELETE /api/memories/{id}`, `POST /api/memories/bulk-delete` |
| `workspace:manage` | Workspace definitions and removal; requires `memory:read`; does not imply `memory:write` or grant workspace access |
| `tag:manage` | Tag registry management; requires `memory:read`; does not imply `memory:write` or bypass tag/memory allowlists |
| `admin` | Reserved; **config and token admin still require the admin cookie** |

### UI presets

| Preset | Scopes |
|--------|--------|
| Read only | `memory:read` |
| Write only | `memory:write` |
| Read + write | `memory:read`, `memory:write` |
| Full memory | read + write + delete |

Missing scope → HTTP **403**. Expired / revoked / bad token → **401**. Organization management scopes are opt-in, never included in default presets, and also available as optional OAuth scopes only when the live user/token grant permits them. Set `MEMORY_ORG_API=1` to enable management routes; reassign/merge/detach operations that rewrite memories additionally require `MEMORY_ORG_DUAL_WRITE=1` and installed organization indexes.

## Optional IP allowlist

When creating a token you can restrict callers to specific IPs or CIDRs
(e.g. `203.0.113.10` or `10.0.0.0/8`). Empty = any IP.

If the server sits behind a reverse proxy, set:

```bash
Environment=MEMORY_TRUST_PROXY=1
```

so the client IP is taken from the first `X-Forwarded-For` hop. Without this,
only the direct TCP peer is checked (often the proxy itself).

## Admin API (cookie session only)

| Method | Path | Notes |
|--------|------|-------|
| `GET` | `/api/tokens` | List (no secrets) |
| `POST` | `/api/tokens` | Create; returns plaintext once |
| `PATCH` | `/api/tokens/{id}` | Update name/scopes/expiry/IPs |
| `POST` | `/api/tokens/{id}/revoke` | Soft revoke |
| `DELETE` | `/api/tokens/{id}` | Hard delete |

Create body example:

```json
{
  "name": "cursor",
  "preset": "read_write",
  "expires_in_days": 30,
  "allowed_ips": ["203.0.113.0/24"]
}
```

Or pass explicit `"scopes": ["memory:read", "memory:write"]` instead of `preset`.

## Security notes

- Prefer short expiry for LLM keys; revoke when a tool is decommissioned.
- Never commit tokens or put them in screenshots/logs.
- Prefer HTTPS in front of the UI before using tokens over the public internet.
- Stdio MCP (`memory-mcp`) does **not** use these tokens — it talks to Mongo/R2
  with local config. Tokens are only for the **hosted HTTP API**.

See also `references/security.md`.
