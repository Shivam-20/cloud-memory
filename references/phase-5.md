# Phase 5 — capture, mirror, metrics, PWA

Contract: `rd/phase-5-integrations.md`.

## Metrics

- Prometheus text: `GET /metrics` (`text/plain; version=0.0.4`)
- JSON snapshot: `GET /api/metrics` (`memory:read`)
- When `MEMORY_ADMIN_PASSWORD` is set, `/metrics` needs admin cookie, `admin` token, or `MEMORY_METRICS_TOKEN`

## Rate limit

Off by default. On the host:

```bash
# systemd Environment=
MEMORY_RATE_LIMIT_PER_MIN=120
```

Over-quota responses are HTTP 429 with `Retry-After`. `/api/health` and `/metrics` are exempt.

## PWA

Install from the browser (HTTPS). Manifest at `/manifest.webmanifest`, worker at `/sw.js`. Offline **read** of the last cached memories list; writes need network.

## Markdown mirror

```bash
memory mirror-export ~/Notes/memory-vault --commit
memory mirror-import ~/Notes/memory-vault
```

Writes `memories/<id>.md` (same as R2). `--commit` runs `git add` + `git commit` if `dest` is a git work tree.

## Import notes / bookmarks

```bash
memory import-notes ~/Obsidian/Vault
memory import-notes ~/Downloads/bookmarks.html
memory import-notes ~/Downloads/Notion-Export.zip
```

Netscape HTML → one `reference` per `<A HREF>` (tag `bookmark`). Markdown trees skip `.obsidian` / `.git`.

## Telegram capture

Uses **telegram-gateway** only (`https://dev4help.in/tg`). Do not poll `api.telegram.org`.

1. BotFather bot → new **service** in gateway admin (one token; `update_mode: off` until cutover).
2. In the memory UI **Tokens** tab, create a token with `memory:read` + `memory:write`. Copy `mem_tok_…`.
3. **Configure → Telegram capture:** paste gateway URL, `tgw_…`, allowed chat ids, API base, and the `mem_tok_…`. Save.
4. Run on the host (env still overrides Configure):

```bash
export TELEGRAM_GATEWAY_URL=https://dev4help.in/tg
export TELEGRAM_GATEWAY_API_TOKEN=tgw_…
export MEMORY_API_BASE=https://llmcontext.duckdns.org
export MEMORY_API_TOKEN=mem_tok_…
export TELEGRAM_ALLOW_CHAT_IDS=123456789   # your chat id
memory telegram-run
```

Commands: `/remember <text>`, `/search <query>`, `/help`. Plain text is stored as a note. Unknown chats are ignored.

Existing bots (day-remind, expense-bot) stay on the gateway unchanged.
