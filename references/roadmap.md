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
- **Deploy:** OCI SSH `ubuntu@100.78.111.76:/opt/memory` (Tailscale; public
  `:22` is REJECT), `memory-ui.service`,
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
| Export / import / backup | `memory_mcp/backup.py` (zip v2: checksummed `manifest.json` + `index.json` + `memories/<id>.md`); strict import validates size/count/member set/SHA-256 before any write (`strict=False` accepts legacy v1 with reported substitutions); bounds on archive (100 MB), members (10k), per-member (10 MB), and total uncompressed (500 MB); `GET /api/export`, bounded streaming `POST /api/import`; `memory export/import`; UI "Export backup" link | ✅ shipped |
| Webhooks log + test | `memory_mcp/webhooks.py` (bounded delivery log); `GET /api/webhooks`, `POST /api/webhooks/test`; Tokens-tab Webhooks panel | ✅ shipped |
| Webhook management | Admin-managed webhook targets (SQLite `webhooks` table) with per-hook event filters + enable toggle; CRUD + per-hook test under `/api/webhooks` (admin cookie); fan-out alongside `MEMORY_WEBHOOK_URL` | ✅ shipped |

Note: usage is counted at the token layer (`touch` on every authenticated
request). Webhook targets = `MEMORY_WEBHOOK_URL` (env, host-level, always on
when set) **plus** webhooks added in the Tokens-tab Webhooks panel; the UI
shows status, managed targets, recent deliveries, and can send tests.
Writes are lost-update safe: `MemoryStore.update()` always compare-and-swaps on
the version it read, and a failed explicit-ID create never deletes an R2 object
that a racing writer may own. `memory repair --dry-run` reports missing R2
bodies, ETag mismatches, and orphan `memories/*.md` objects without changing
anything (destructive repair is intentionally not implemented).
Health probes are split: `/api/health` is process liveness (always 200) while
`/api/ready` returns 200 only when Mongo and R2 answer, else 503 with stable
`mongo_unavailable` / `r2_unavailable` codes and no config or exception text.
Critical endpoint failures (export/import) return explicit status codes with a
`request_id` correlation token instead of HTTP 200 error envelopes.
`/metrics` adds a bounded request-latency histogram
(`memory_http_request_duration_seconds`), dependency-failure counters
(`memory_dependency_failures_total`, fed by `/api/ready`), and backup outcome
counters (`memory_backup_operations_total`). The rate limiter sweeps idle
identities, and `/oauth/register` has its own per-IP fixed-window bucket so
anonymous client registration stays throttled even with the general limiter
disabled.
Deploys are staged: `scripts/deploy-oci.sh` installs each build into
`/opt/memory-releases/<id>` (own venv), flips the `/opt/memory/current`
symlink atomically, gates on `/api/ready` plus an optional bearer CRUD smoke,
and rolls back to the previous release on failure; `MEMORY_DEPLOY_DRY_RUN=1`
prints every command without SSH or restart.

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

- ✅ **Multi-user accounts + roles** — Mongo `users` / `signup_requests` (PBKDF2); roles
  `viewer`/`editor`/`admin` → scopes; cookie sessions resolve to a role;
  `GET/POST /api/users`, `PATCH/DELETE /api/users/{username}` (admin); Users
  panel on the Tokens tab. Env admin stays the bootstrap root. *(Per-user memory
  ownership is a follow-up — roles gate actions, not visibility, for now.)*
- ✅ **Built-in OAuth 2.1 for remote MCP** — browser sign-in for Claude Code and
  other MCP-over-HTTP clients using existing users/roles; PKCE, DCR, hashed
  scoped tokens, RFC 9728/8414 discovery. See
  `references/mcp-oauth-plan.md` and `references/security.md`.
- ⬜ **SSO / OIDC** for the admin UI (replaces the shared password).
- ✅ **Scoped tokens beyond own/all** — project/tag/scope allowlists
  (`allowed_projects` / `allowed_tags` / `allowed_memory_scopes`) plus the
  `scope_acl` flag that turns the memory `scope` field into an access
  boundary (global visible, project needs the allowlist, agent needs a
  matching token name, user owner-only). See
  `rd/http-metadata-scoped-tokens.md`. *(Follow-up: move allowlist/ACL
  enforcement into `MemoryStore` so Mongo and Python predicates can't drift.)*

Touches auth, tokens, UI; treat as a project.

## Phase 5 — Integrations & reach  *(in progress)*

- ✅ **Telegram capture** — `memory telegram-run` polls telegram-gateway inbound (`/v1/inbound/updates`) and POSTs to the memory HTTP API. Slack / browser extension / save-links still later.
- ✅ **Git markdown mirror** — `memory mirror-export` / `mirror-import` (`memories/<id>.md`; optional `--commit`).
- ✅ **Obsidian / Notion / bookmarks import** — `memory import-notes`.
- ✅ **`GET /metrics`** Prometheus text + `GET /api/metrics` JSON. Uptime probe remains `scripts/uptime-check.sh`.
- ✅ **Rate limiting** — `MEMORY_RATE_LIMIT_PER_MIN` (default off).
- ✅ **Hosted vs self-hosted onboarding** — `memory setup` prompts for a mode;
  hosted validates a Bearer `GET /api/memories?limit=1` and never asks for
  Mongo/R2, self-hosted must pass a store→search→get→delete probe (deleted in
  `finally`) before the config is written.
- ✅ **PWA** — `/manifest.webmanifest` + `/sw.js` (offline read of cached list).
- ⬜ Slack bot, Chrome “save this”, save-links wiring.
- ⬜ Hosted Prometheus scrape + Grafana.

Details: `rd/phase-5-integrations.md`, `references/phase-5.md`.

## Scaling — shared state in Mongo  *(in progress)*

- ✅ **SQLite stores → Mongo** — API tokens + usage, webhooks and OAuth
  clients/codes/tokens/consents moved from `tokens.db` / `oauth.db` into the
  memories database (users already were). One cached `MongoClient` per process
  (`memory_mcp/mongo_db.py`); OAuth codes and refresh tokens are single-use via
  atomic `find_one_and_update`; TTL indexes clean expired OAuth rows. Legacy
  files import once and are renamed (`memory migrate-sqlite [--dry-run]`).
  `creds.db` stays local (it holds the Mongo URI).
- ⬜ Shared rate limiter, login/signup throttles and metrics (still
  in-process), then multiple uvicorn workers / instances.

## Suggested immediate next step

Phases 0–4 are largely shipped (Phase 2 semantic search + Phase 3 dedup/merge
landed; scoped tokens + scope ACL closed 2026-11-28). Next up: **Phase 4 SSO**
or the remaining Phase 5 items (Slack/browser capture, Prometheus scrape),
plus the small follow-ups: raw-`uvicorn` bind guard and moving token
enforcement into `MemoryStore`.

To activate semantic search + dedup on prod: set `embedding_provider =
"cloudflare"` + a Workers AI token in **Configure → Semantic search**, then run
`memory embed-backfill` on the host.

## Product phases 6–11 — local implementation

Local implementations and tests are available. Production rollout and several functional gates remain open. See the [detailed implementation plan](product-phases-6-11.md) for the feature backlog, dependencies, verification and rollback criteria. These product phases are separate from the workspace organization migration sequence.

| Phase | Focus |
|---|---|
| [6](product-phases-6-11.md#phase-6) | Context builder, importance, workspace selection, feedback and decay |
| [7](product-phases-6-11.md#phase-7) | Session handoffs, templates, decision tracking, lessons and onboarding |
| [8](product-phases-6-11.md#phase-8) | Conflicts, supersession, historical queries, timeline and health |
| [9](product-phases-6-11.md#phase-9) | Secret screening, approval inbox, conversation capture and consolidation |
| [10](product-phases-6-11.md#phase-10) | Browser extension, desktop capture, command palette and digest |
| [11](product-phases-6-11.md#phase-11) | Workspace permissions, access simulator, private memories and retrieval audit |
