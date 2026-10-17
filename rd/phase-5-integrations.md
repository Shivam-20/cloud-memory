# RD: phase-5-integrations

## Goal

Ship Phase 5 of the memory product so the hosted store is usable outside the
admin UI and LLM tools: capture notes from Telegram (via the existing
telegram-gateway), keep a git/Obsidian markdown mirror, import bookmarks and
vaults, expose Prometheus metrics, rate-limit the HTTP API, and make the web
UI an installable PWA with offline **read**.

## Scope

In:
- `GET /metrics` Prometheus text (no extra Python deps)
- `GET /api/metrics` JSON snapshot for the dashboard
- In-process rate limiter (per token id or client IP); 429 + `Retry-After`
- PWA: web app manifest + service worker (cache shell + last memories list)
- `memory mirror-export` / `memory mirror-import` (directory of `.md`; optional `git commit`)
- `memory import-notes` — Obsidian/Notion markdown folder or zip, Netscape `bookmarks.html`
- Telegram capture worker: `memory telegram-run` polling telegram-gateway inbound, POSTing to the memory HTTP API
- Docs: this RD, roadmap Phase 5 rows, CLI/help, `references/phase-5.md`

Out:
- Slack bot, Chrome extension, save-links code changes (reuse later)
- Creating a BotFather token or registering the gateway service (operator step)
- Atlas/Vectorize; new Python dependencies
- Native iOS/Android apps; offline **write**
- Prometheus server / Grafana dashboards on OCI
- Changing day-remind or expense-bot

## Acceptance criteria

- [x] AC1: `GET /metrics` returns Prometheus text with `memory_http_requests_total` after at least one request — `tests/test_phase5.py::test_metrics_prometheus_after_health`
- [x] AC2: Exceeding `MEMORY_RATE_LIMIT_PER_MIN` returns HTTP 429 with `Retry-After` — `test_rate_limit_returns_429` (on `/api/schema`)
- [x] AC3: `/` HTML links `manifest.webmanifest`; `/sw.js` is served with `Service-Worker-Allowed: /` — `test_pwa_manifest_and_sw`
- [x] AC4: `mirror-export` writes `memories/<id>.md`; `mirror-import` restores them — `test_mirror_roundtrip`
- [x] AC5: `import-notes` from Netscape HTML creates one memory per `<A HREF>` — `test_import_notes_bookmarks`
- [x] AC6: `import-notes` from a folder of `.md` stores title/body — `test_import_notes_obsidian_md`
- [x] AC7: Telegram `/remember` stores; unknown chats ignored — `test_telegram_remember_and_ignore_chat`
- [x] AC8: `/api/health` is never rate-limited — `test_health_not_rate_limited`

## Constraints & invariants

- Match existing envelopes `{"ok": true|false, "error": "..."}` for JSON APIs
- `/api/health` stays public and unmetered
- `/metrics` is public when admin auth is off (local/tests); when
  `MEMORY_ADMIN_PASSWORD` is set, require admin cookie, Bearer with `admin`,
  or `MEMORY_METRICS_TOKEN`
- Rate limit default **off** (`MEMORY_RATE_LIMIT_PER_MIN=0`) so existing tests
  and agents are unchanged; enable on the host via env
- Do not rsync/overwrite `~/.config/memory` on deploy
- Telegram worker never polls `api.telegram.org` directly (avoids 409 with gateway)
- One memory = one `.md`; import skips existing ids (same as zip import)
- UI: production `index.html` / `app.js` may change (user asked to implement Phase 5)
- No secrets in logs; mask tokens

## References (researched)

Existing code:
- Health + auth middleware: `server/memory_mcp/web/app.py` (`PUBLIC_API_PATHS`, `auth_middleware`)
- Login limiter pattern: `server/memory_mcp/web/auth.py` (`LOGIN_MAX_FAILURES`, `_login_fails`)
- Zip export/import: `server/memory_mcp/backup.py` (`export_bytes`, `import_bytes`, skip existing ids)
- Frontmatter: `server/memory_mcp/schema.py` (`parse_markdown`, `FRONTMATTER_KEYS`)
- Store write: `server/memory_mcp/store.py` `store()`
- CLI export: `server/memory_mcp/cli.py` `export` / `import`
- HTTP client style (stdlib urllib): `server/memory_mcp/embeddings.py` `_request`
- Uptime probe: `scripts/uptime-check.sh`
- telegram-gateway (OCI, `https://dev4help.in/tg`): inbound `GET /v1/inbound/updates`, `POST /v1/inbound/ack`, outbound `POST /v1/telegram/{method}`; app Bearer `tgw_…`. Fact `58b3081a65144b919294eb621c94e3bf`. Do not start a second `getUpdates` poller.

External:
- Prometheus text format 0.0.4: `text/plain; version=0.0.4; charset=utf-8`; `# HELP` / `# TYPE`; `name{label="value"} number` ([Prometheus exposition formats](https://prometheus.io/docs/instrumenting/exposition_formats/))
- Official FastAPI scrape via `prometheus_client.make_asgi_app` — **not used** (no new dep); hand-roll counters
- PWA installable: manifest needs `name`, `icons`, `start_url`, `display` (`standalone`); Chromium wants 192+512 PNG — we ship SVG `logo.svg` with `sizes: any` ([MDN making PWAs installable](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Guides/Making_PWAs_installable))
- Service worker must control `/` → serve `/sw.js` with `Service-Worker-Allowed: /`
- Netscape bookmarks: `<DT><A HREF="{url}">title</A>` nested in `<DL>` ([Netscape Bookmarks File Format](https://github.com/FlyingWolFox/Netscape-Bookmarks-File-Parser/wiki/Netscape-Bookmarks-File-Format))

## Open questions

Resolved:
- Capture channel: **Telegram only** in this build (user: telegram uses; other capture is fine later)
- Slack / browser extension: out of scope
- Rate limit default: **off** until env set on OCI
- Metrics scrape auth: admin or `MEMORY_METRICS_TOKEN` when password auth is on
