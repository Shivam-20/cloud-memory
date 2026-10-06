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

## Phase 0 — Hardening & quick wins  *(shipped; tag/bulk UI pending)*

| Item | What | Status |
|---|---|---|
| Auto cache-busting | `/` injects a computed `?v=<hash>` (asset size+mtime) | ✅ shipped |
| Tag management | `GET /api/tags`, `POST /api/tags/rename|delete`; `memory tags/tag-rename/tag-delete` — rewrites Mongo + R2 frontmatter | ✅ shipped (API/CLI; UI pending) |
| Bulk edit | `POST /api/memories/bulk-edit` (add/remove tags, set scope/project; owner-guarded) | ✅ shipped (API/CLI; UI pending) |
| Token expiry reminders | `TokenStore.expiring`, `GET /api/tokens/expiring`, `memory token-expiry [--notify]` | ✅ shipped |

Prereqs: none. Deps: none.

## Phase 1 — Observability & data safety  *(medium)*

| Item | What | Effort |
|---|---|---|
| Token usage analytics | Extend `TokenStore.touch()` to bump a counters table; per-token panel + sparkline | M |
| Export / import / backup | `memory export` (zip of `.md` + `index.json`), `memory import`, scheduled R2 snapshot | M |
| Webhooks UI + log | Configurable URL + event selection + delivery log (extends `_fire_webhook`) | M |

Note: the audit store logs mutations + logins, **not** read usage — usage
analytics needs the new counter.

## Phase 2 — Semantic search  *(locked plan)*

- Embeddings client (CF Workers AI) → store on write/update → `memory
  embed-backfill` → hybrid `mode=semantic|keyword|hybrid` on API/MCP/CLI.
- Prereq: Cloudflare API token with **Workers AI:Read**.
- Scaling path: Cloudflare Vectorize or Atlas Vector Search at ~50k+ memories.

Details: `references/semantic-search-plan.md`.

## Phase 3 — Memory lifecycle & quality  *(medium–large)*

- **Versioning / history** — R2 versions or a history collection; per-memory diff + restore.
- **Dedup / merge** — detect near-duplicates (cosine) and merge.
- **Explicit links + graph** — `related_ids` (auto-suggested) and a graph view.

Deps: benefits from Phase 2 embeddings.

## Phase 4 — Identity & collaboration  *(large)*

- **Multi-user accounts + roles** (viewer/editor/admin); enforce the `user` scope
  and per-user ownership.
- **SSO / OIDC** for the admin UI (replaces the shared password).
- **Scoped tokens beyond own/all** — restrict a token to a project/tag/scope set.

Touches auth, tokens, UI; treat as a project.

## Phase 5 — Integrations & reach  *(ongoing)*

- Capture: Slack/Telegram bot, browser extension (reuse `telegram-gateway`, `save-links`).
- Git sync (markdown mirror) + import from Obsidian/Notion/bookmarks.
- Observability (`/metrics`, latency/error dashboard, uptime probe).
- Rate limiting; mobile PWA (installable, offline read).

## Suggested immediate next step

Phase 0 is shipped — next up: the **tag/bulk-edit UI** (backend/API already
done), then **Phase 1** (observability & data safety), then **Phase 2**
(semantic search) once the Cloudflare Workers AI token is available.
