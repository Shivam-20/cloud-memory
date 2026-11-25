# Memory skill — feature roadmap (phased)

The agreed build order for the memory project. Each phase is shippable on its
own. "Locked" decisions are settled; everything else is a proposal.

## Locked decisions

- **Memory lifecycle:** active / archived (soft-delete) / deleted (hard); archive
  is Mongo-only and never rewrites R2. (`references/archive-unarchive-plan.md`)
- **Token scoping:** `memory_access` = `own` (default) | `all`, orthogonal to
  read/write/delete scopes. (`references/token-memory-scoping-plan.md`)
- **Token UI:** preset cards + live scope preview + custom scopes; bounded list
  with filter/pagination; rotate/edit; secret modal with MCP + curl snippets.
  (`references/token-ui-plan.md`)
- **Semantic search:** Cloudflare Workers AI `@cf/baai/bge-base-en-v1.5`,
  **768-dim**, in-app cosine in the existing `embedding` field, hybrid with
  `$text`, no Atlas M10+ upgrade. (`references/semantic-search-plan.md`)
- **Deploy:** OCI `ubuntu@161.118.181.5:/opt/memory`, `memory-ui.service`,
  `./scripts/deploy-oci.sh sync`. (`references/deploy-oci.md`)

## Phase 0 — Hardening & quick wins  *(✅ shipped)*

| Item | What | Status |
|---|---|---|
| Auto cache-busting | `/` injects a computed `?v=<hash>` (asset size+mtime) | ✅ shipped |
| Tag management | `GET /api/tags`, `POST /api/tags/rename|delete`; `memory tags/tag-rename/tag-delete`; Memories-tab **Manage tags** modal | ✅ shipped |
| Bulk edit | `POST /api/memories/bulk-edit` (add/remove tags, set scope/project; owner-guarded); **Bulk edit** modal | ✅ shipped |
| Token expiry reminders | `TokenStore.expiring`, `GET /api/tokens/expiring`, `memory token-expiry [--notify]` | ✅ shipped |

Prereqs: none. Deps: none.

## Phase 1 — Observability & data safety  *(✅ shipped)*

| Item | What | Status |
|---|---|---|
| Token usage analytics | `token_usage` counter bumped in `TokenStore.touch()`; `usage_totals`/`usage_series`; `GET /api/tokens/usage`; `memory token-usage`; per-token "N req/30d" in the UI | ✅ shipped |
| Export / import / backup | `memory_mcp/backup.py` (zip: `manifest.json` + `index.json` + `memories/<id>.md`); `GET /api/export`, `POST /api/import`; `memory export/import`; UI "Export backup" link | ✅ shipped |
| Webhooks log + test | `memory_mcp/webhooks.py` (bounded delivery log); `GET /api/webhooks`, `POST /api/webhooks/test`; Tokens-tab Webhooks panel | ✅ shipped |
| Webhook management | Admin-managed webhook targets (SQLite `webhooks` table) with per-hook event filters + enable toggle; CRUD + per-hook test under `/api/webhooks` (admin cookie); fan-out alongside `MEMORY_WEBHOOK_URL` | ✅ shipped |

Note: usage is counted at the token layer (`touch` on every authenticated
request). Webhook targets = `MEMORY_WEBHOOK_URL` (env, host-level, always on
when set) **plus** webhooks added in the Tokens-tab Webhooks panel; the UI
shows status, managed targets, recent deliveries, and can send tests.

## Phase 2 — Semantic search  *(✅ shipped)*

- ✅ Cloudflare Workers AI embeddings (`@cf/baai/bge-base-en-v1.5`, 768-dim) via
  `memory_mcp/embeddings.py`; embed on store/update; `memory embed-backfill`;
  hybrid `mode=keyword|semantic|hybrid` on `GET /api/memories` + a UI selector.
  Configure in the **Semantic search** section (provider/model/dims + CF token).
- Prereq: Cloudflare API token with **Workers AI:Read**.
- Scaling path: Cloudflare Vectorize or Atlas Vector Search at ~50k+ memories.

Details: `references/semantic-search-plan.md`.

## Phase 3 — Memory lifecycle & quality  *(in progress)*

- ✅ **Versioning / history** — `update()` snapshots the prior state into
  `<collection>_history`; `GET /api/memories/{id}/history[/{v}]`,
  `POST .../restore`; CLI `memory history|restore`; UI History modal (View +
  Restore).
- ✅ **Dedup / merge** — `store.duplicates()` (cosine clustering of active
  memory embeddings) + `store.merge()` (union tags/links into the kept memory,
  archive the rest); `GET /api/memories/duplicates`, `POST /api/memories/merge`;
  CLI `memory duplicates|merge`. Needs Phase 2 embeddings.
- ✅ **Explicit links + graph** — `related_ids` (frontmatter + index); `link`/
  `unlink`/`related` + `GET /api/graph`; CLI `memory link|unlink|related|graph`;
  UI Links section + a Graph modal (SVG).

Deps: dedup benefits from Phase 2 embeddings; versioning + links are independent.

## Phase 4 — Identity & collaboration  *(in progress)*

- ✅ **Multi-user accounts + roles** — SQLite `users.db` (PBKDF2); roles
  `viewer`/`editor`/`admin` → scopes; cookie sessions resolve to a role;
  `GET/POST /api/users`, `PATCH/DELETE /api/users/{username}` (admin); Users
  panel on the Tokens tab. Env admin stays the bootstrap root. *(Per-user memory
  ownership is a follow-up — roles gate actions, not visibility, for now.)*
- ✅ **Built-in OAuth 2.1 for remote MCP** — browser sign-in for Claude Code and
  other MCP-over-HTTP clients using existing users/roles; PKCE, DCR, hashed
  scoped tokens, RFC 9728/8414 discovery. See
  `references/mcp-oauth-plan.md` and `references/security.md`.
- ⬜ **SSO / OIDC** for the admin UI (replaces the shared password).
- ⬜ **Scoped tokens beyond own/all** — restrict a token to a project/tag/scope set.

Touches auth, tokens, UI; treat as a project.

## Phase 5 — Integrations & reach  *(in progress)*

- ✅ **Telegram capture** — `memory telegram-run` polls telegram-gateway inbound (`/v1/inbound/updates`) and POSTs to the memory HTTP API. Slack / browser extension / save-links still later.
- ✅ **Git markdown mirror** — `memory mirror-export` / `mirror-import` (`memories/<id>.md`; optional `--commit`).
- ✅ **Obsidian / Notion / bookmarks import** — `memory import-notes`.
- ✅ **`GET /metrics`** Prometheus text + `GET /api/metrics` JSON. Uptime probe remains `scripts/uptime-check.sh`.
- ✅ **Rate limiting** — `MEMORY_RATE_LIMIT_PER_MIN` (default off).
- ✅ **PWA** — `/manifest.webmanifest` + `/sw.js` (offline read of cached list).
- ⬜ Slack bot, Chrome “save this”, save-links wiring.
- ⬜ Hosted Prometheus scrape + Grafana.

Details: `rd/phase-5-integrations.md`, `references/phase-5.md`.

## Suggested immediate next step

Phases 0–4 are largely shipped (Phase 2 semantic search + Phase 3 dedup/merge
landed). Next up: **scoped tokens** (project/tag-restricted) or **Phase 4 SSO**,
then remaining Phase 5 (Slack/browser capture, Prometheus scrape).

To activate semantic search + dedup on prod: set `embedding_provider =
"cloudflare"` + a Workers AI token in **Configure → Semantic search**, then run
`memory embed-backfill` on the host.
