## Learned User Preferences

- For UI redesign work, only modify sample files (`sample-design.html`, `sample-design.css`, `sample-capture.html`, and plan docs) unless explicitly asked; keep production `index.html` and `app.js` unchanged.
- Use a sample-first workflow: build and review the `/sample` mockup before porting changes to production.
- API guide and skill-prompt content should be written for LLM clarity with step-by-step MCP and HTTP setup paths.
- For personal GitHub (`gh`, pushes, PRs), use **Shivam-20** only—not **s-iwell** or default `github.com` (investwell). SSH remotes: `git@github-shivam20:Shivam-20/<repo>.git`.
- Create git commits and pushes only when the user explicitly asks.

## Learned Workspace Facts

- UI design preview is at `/sample` (static mock with fake data); capture-chat mock is at `/sample/capture`; production live UI is at `/`.
- This checkout is **memory** (Mongo + R2). **Second Memory** is a separate product (sibling clone `/Users/shivam/Dev/Projects/second-memory`, live chat at `/sm`); do not mix its chat/admin UI or Botkeep deploy with this repo.
- Web UI starts with `memory ui` after installing the server package (`cd server && pip install -e .`).
- Memory integrates via two paths: local MCP (`memory setup` → `memory mcp install`) or remote HTTP API with Bearer tokens.
- Search modes: `hybrid` (default), `semantic` (meaning), `keyword`. CLI `memory search "…" --mode semantic`; HTTP `?mode=semantic`; MCP `memory_search(..., mode="semantic")`.
- Phase 5 (in repo): `GET /metrics`, `MEMORY_RATE_LIMIT_PER_MIN`, PWA, `memory mirror-export|mirror-import`, `memory import-notes`, `memory telegram-run` via telegram-gateway. RD: `rd/phase-5-integrations.md`.
- Deploy target is OCI: SSH `ubuntu@100.78.111.76` (Tailscale; public `:22` is REJECT) → `/opt/memory`, unit `memory-ui.service`, public `https://llmcontext.duckdns.org`. Deploy with `./scripts/deploy-oci.sh sync` (or `push`); guide in `references/deploy-oci.md`.
- GitHub canonical repo is **Shivam-20/cloud-memory** (redirects may still accept the old memory repo URL).
- Local web UI dev port **8787** (`memory ui --no-browser --port 8787`; `MEMORY_UI_PORT` in `~/.config/memory/local-ui.env`).
- Local prod-parity: sync `~/.config/memory/` from OCI (`config.toml`, `creds.db`, `local-ui.env`); Atlas Network Access must allow the Mac’s public IP for Mongo locally. Only `creds.db` (holds the Mongo URI) stays SQLite. Users (`users`, `signup_requests`), API tokens (`api_tokens`, `token_usage`), webhooks (`webhooks`), OAuth (`oauth_clients`, `oauth_codes`, `oauth_tokens`, `oauth_consents`), API rate limits (`http_rate_limits`), auth throttles (`auth_throttles`) and shared HTTP metrics (`http_metrics`) live in Mongo via the shared client in `memory_mcp/mongo_db.py`. Rate-limit/auth throttle documents expire via TTL indexes; metric counters are durable. Leftover `users.db` / `tokens.db` / `oauth.db` are imported once (only into empty collections) and renamed `*.migrated-to-mongo`; `memory migrate-sqlite [--dry-run]` runs it explicitly.
- Users People list includes pending signup requests as rows (Approve / Deny). Do not add a separate Access requests card (`#requests-panel` was removed).
- Signed-in UI chrome is Material (`.app-page`, 1080px, sentence case). Main nav uses 48px primary tabs with an oxide underline on the active item; below 720px, Skill and Help fold into a top-bar **More** menu. Ledger CSS in `reading-room.css` is leftover; override it at the file end with `#tab-*`.

## Memory model

- A memory = Mongo index doc + R2 `.md` object. Doc fields: `title`, `type`, `tags`, `scope`, `project`, `agent`, `source`, `owner`, `created_at`, `updated_at`, `expires_at`, plus index-only `archived_at`.
- Lifecycle: **active** (default) / **archived** (soft-delete; content kept) / deleted (hard). List with `GET /api/memories?status=active|archived|all`; `POST /api/memories/{id}/archive` and `/unarchive`; bulk `bulk-archive` / `bulk-unarchive`; `POST /api/memories/purge-archived` permanently deletes archived. CLI: `memory archive|unarchive|purge`, `memory list --archived`. Archive is Mongo-only and never rewrites R2.

## API tokens & memory scoping

- Tokens carry `scopes` (`memory:read|write|delete`, `admin`) **and** `memory_access` (`own` | `all`), which are independent.
- `memory_access` **defaults to `own`**: an own token sees only memories it created (`owner == token_id`). `all` sees everything. Owner filtering applies to list/search/stats/get and is enforced on archive/update/delete/purge (violations → HTTP 403).
- Admins choose `memory_access` at creation (UI "Memory access" selector or the `memory_access` body field) and can flip existing tokens with the per-token "Make own-only / Make all-access" button (or `PATCH /api/tokens/{id}`).
- Memories created before ownership was introduced have `owner = null` and are invisible to own tokens.
- `/api/schema` is readable by any token with `memory:read`.

## Web UI auth

- Two session kinds: **admin** (password cookie) and **token** (Bearer kept in `localStorage`, "Sign in with an API token instead"). The server prefers Bearer over the cookie, so password login clears any stored token.
- Admin-cookie-only routes: `/api/config`, `/api/tokens`, `/api/audit`, `/api/test`, `/api/derive-endpoint`. The Configure/Tokens/Audit tabs are hidden and blocked for token sessions.

## Roadmap & plans (locked decisions)

Build order and locked design decisions live in
[`references/roadmap.md`](references/roadmap.md). Highlights:

- **Phases:** 0 hardening/quick wins → 1 observability & data safety → 2 semantic
  search → 3 lifecycle & quality → 4 identity & collaboration → 5 integrations.
- **Semantic search (locked):** Cloudflare Workers AI `@cf/baai/bge-base-en-v1.5`,
  **768-dim**, in-app cosine in the existing `embedding` field, hybrid with
  `$text`, no Atlas M10+ upgrade. Prereq: a Cloudflare API token with
  **Workers AI:Read**. Plan: `references/semantic-search-plan.md`.
- Detailed plans: `references/archive-unarchive-plan.md`,
  `references/token-memory-scoping-plan.md`, `references/token-ui-plan.md`,
  `references/semantic-search-plan.md`, `references/roadmap.md`.
- Static assets are cache-busted **at serve time**: `/` injects a computed
  `?v=` (from asset size+mtime) into `index.html`, so UI deploys take effect
  without a manual bump. (`_asset_version()` in `web/app.py`.)

