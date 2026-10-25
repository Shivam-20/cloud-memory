---
name: remote-memory
description: >-
  ALWAYS-ON global memory at https://llmcontext.duckdns.org. Use at session start, during work, and at
  end of every substantial task. Supports HTTP API (Bearer token) and local MCP
  tools (memory_store, memory_search, …). Recall preferences + relevant memory;
  store/update durable knowledge; sync this skill; run skills-sync when available.
  Triggers: remember, recall, save, decision, preference, setup, MCP, end of task.
---

# remote-memory — ALWAYS-ON skill

Use global memory on **every** session. Do **not** wait for the user to ask.
**Recall first** → work → **store/update** durable knowledge → **end-of-task checklist**.

## START HERE — pick your integration

| Mode | Best for | How you call it |
|------|----------|-----------------|
| **HTTP API** | Hosted server at `https://llmcontext.duckdns.org` | `curl` / `fetch` with `Authorization: Bearer …` |
| **Local MCP** | Package on your machine + MCP-capable agent | Tool calls: `memory_store`, `memory_search`, … |

Both modes use the same memory service and data. You can use one or both.

### Path A — HTTP API (this hosted server)

1. Admin UI → **API Tokens** → Create token (`memory:read`, `memory:write`, `memory:delete` as needed).
2. Set environment:
   ```bash
   export MEMORY_API_BASE="https://llmcontext.duckdns.org"
   export MEMORY_API_TOKEN="mem_tok_…"   # copy secret once — shown only at creation
   ```
3. Test:
   ```bash
   curl -sS -H "Authorization: Bearer ${MEMORY_API_TOKEN}" "https://llmcontext.duckdns.org/api/memories?limit=3"
   ```
   Expect `{"ok":true,"rows":[...],...}`. The list key is **`rows`** (not `memories` / `results`).
4. Install this skill file into your agent's skills dir (see **Install skill** below).

### Path B — Local MCP server (Cursor, Claude Code, Codex, …)

1. Install the package (from the memory repo):
   ```bash
   cd <memory-repo>/server && pip install -e .
   ```
2. Configure MongoDB Atlas + Cloudflare R2:
   ```bash
   memory setup          # interactive wizard; tests both connections
   memory setup --check  # verify later
   ```
   Credentials save to `~/.config/memory/creds.db` — **do not** put secrets in `mcp.json`.
3. Register MCP with every detected tool:
   ```bash
   memory mcp install       # writes server entry for Cursor, Claude, Codex, …
   memory mcp status        # Registered ✓ per tool
   memory mcp install --dry-run   # preview only
   ```
4. Verify in your agent: call **`memory_stats()`** — should return counts without error.

#### MCP config snippets (if manual install needed)

**Cursor** — `~/.cursor/mcp.json`:
```json
{
  "mcpServers": {
    "memory": {
      "command": "python",
      "args": ["-m", "memory_mcp.server"]
    }
  }
}
```

**Claude Code:**
```bash
claude mcp add memory -- python -m memory_mcp.server
claude mcp list
```

**Codex / Copilot CLI:**
```bash
codex mcp add memory -- python -m memory_mcp.server
```

**Generic stdio MCP client** — server name should be `memory` so tools appear as `memory_store`, `memory_search`, etc.

### MCP tools reference

| Tool | Purpose | When to use |
|------|---------|-------------|
| `memory_store` | Write a memory (markdown document + searchable index). Optional index-only `metadata` object. | User says remember/save, or you learn a durable fact/decision/preference. |
| `memory_search` | Search by meaning (semantic), keyword, or hybrid (default). Optional type/scope/tag filters; returns previews. | Session start, recall questions, before storing duplicates. Use mode=semantic when the query is natural language. |
| `memory_get` | Fetch one memory's full markdown body. | A search preview matches — do not fetch every result. |
| `memory_update` | Patch fields on an existing memory, incl. `metadata`. | Correcting or extending an existing memory — prefer over duplicate POST/store. |
| `memory_delete` | Remove a memory permanently. | User asks to forget/remove, or content is obsolete. |
| `memory_archive` | Soft-delete: hide from default list/search; content kept. | User wants a memory out of the way but possibly recoverable. |
| `memory_unarchive` | Restore an archived memory to the active set. | Recalling or reviving a previously archived memory. |
| `memory_list` | Browse/filter without full-text search. | Empty query browse by type, scope, or tags. |
| `memory_stats` | Counts by type, scope, and project. | Health check after MCP install, or overview questions. |
| `memory_download` | Download raw .md or presigned URL. | User wants the portable file outside the agent. |

**MCP workflow:** `memory_search(query="…", mode="hybrid")` → read previews → `memory_get(id)` only for the best match → `memory_update` if exists else `memory_store`.

`memory_store` / `memory_update` also accept an optional `metadata` object (index-only; returned by search/get). HTTP-only extras with no MCP tool yet: compare-and-swap update (`If-Match` / `expected_version`, HTTP 412 on stale) and batch get (`POST /api/memories/batch`) — use the HTTP path in **HTTP API operations** below for those.

**Search modes** (default `hybrid`):
- HTTP: `GET /api/memories?q=…&mode=hybrid|semantic|keyword`
- CLI: `memory search "…" --mode semantic`
- MCP: `memory_search(query="…", mode="semantic")`
- `hybrid` = keyword `$text` + vector meaning (RRF). `semantic` = meaning only. `keyword` = full-text only. Semantic/hybrid fall back to keyword if embeddings are off.

## Configuration (HTTP)

- **Base URL:** `https://llmcontext.duckdns.org` (env `MEMORY_API_BASE`)
- **Auth:** `Authorization: Bearer <token>`
- Use the API token from env `MEMORY_API_TOKEN` (Bearer token issued in the memory admin UI → API Tokens).
- **Token file (optional):** `~/.grok/skills/remote-memory/.env` — source when env unset:
  `set -a && source "$HOME/.grok/skills/remote-memory/.env" && set +a`
- **JSON guide:** `https://llmcontext.duckdns.org/api/guide` (includes MCP + HTTP setup)
- **OpenAPI:** `https://llmcontext.duckdns.org/openapi.json` · **Swagger:** `https://llmcontext.duckdns.org/docs`
- **This prompt:** `https://llmcontext.duckdns.org/api/skill-prompt` · **Skill pack:** `https://llmcontext.duckdns.org/api/skill-pack.zip`

**Response envelope:** success `{"ok": true, ...}` · error `{"ok": false, "error": "..."}`.
**HTTP 401** → token missing/expired (create in API Tokens). **403** → need broader scopes.

## ALWAYS-ON workflow (every session)

1. **Recall at start** (do not wait to be asked):
   - HTTP: `GET /api/memories?type=preference&limit=20` and `GET /api/memories?q=<topic>&mode=hybrid&limit=20`
   - MCP: `memory_search(query="", type="preference")` and `memory_search(query="<topic>", mode="hybrid")`
   - Natural-language recall: add `mode=semantic` / `--mode semantic`.
2. Show top **snippets**; fetch full body only when needed (`GET /api/memories/{id}` or `memory_get`).
3. **During work** — store or update durable facts, decisions, preferences, tasks **same turn**.
4. **Search before store** — if a match exists, `PATCH` / `memory_update`; else `POST` / `memory_store`.
5. **Never** store secrets, passwords, API tokens, or private keys.

## End-of-task checklist (required)

After every substantial task (feature, fix, review, setup, design decision):

1. **Update memory** — search first; `PATCH`/`memory_update` or `POST`/`memory_store` (`decision` / `fact` / `preference` preferred). One memory = one idea.
2. **Sync remote-memory skill** to local tool dirs:
   - From memory repo: `./scripts/sync-remote-skill.sh`
   - Or: `curl -fsS "https://llmcontext.duckdns.org/api/skill-prompt?format=text" > ~/.cursor/skills/remote-memory/SKILL.md` (adjust path per tool).
3. **skills-sync** — if installed, run at end of task after skill changes. If missing, search memory for `skills-sync` — do not skip silently.

## When to store / update

| Event | type | scope |
|-------|------|--------|
| User preference or standing rule | `preference` | `global` |
| Architecture / product choice + why | `decision` | global or project |
| Verified fact / env setup | `fact` | global or project |
| Open work item | `task` | project |
| PR review ledger / doc | `note` or `reference` | project |
| Reusable snippet | `code` | project |

Default scope **`global`** unless clearly project-specific. **Do not** store ephemeral scratch or secrets.

## HTTP API operations

### 1. Search / list (`memory:read`)

```http
GET https://llmcontext.duckdns.org/api/memories?q={query}&mode=hybrid&type={optional}&scope={optional}&tag={optional}&project={optional}&limit=20&page=1
Authorization: Bearer ${MEMORY_API_TOKEN}
```

- `mode`: `hybrid` (default) | `semantic` | `keyword`. Use `semantic` for meaning, `keyword` for exact terms.
- `tag` (repeatable, OR) and `project` (exact) filter the index. Invalid type/scope/status/mode/empty tag or project → HTTP 400.
- Omit `q` → newest first. Pagination: `page` (1-based), `limit` (1–200).
- Response: `rows[]` (id, title, type, tags, scope, snippet, timestamps), `total`, `page`, `page_size`, `total_pages`.

### 2. Get full memory (`memory:read`)

```http
GET https://llmcontext.duckdns.org/api/memories/{id}
Authorization: Bearer ${MEMORY_API_TOKEN}
```

Returns `memory` with full `content` (markdown) and `version`.

### 2b. Batch get (`memory:read`)

```http
POST https://llmcontext.duckdns.org/api/memories/batch
Authorization: Bearer ${MEMORY_API_TOKEN}
Content-Type: application/json

{ "ids": ["id-1", "id-2"] }
```

Up to 50 ids. Response: `memories[]` plus `errors[]` for missing or forbidden ids.

### 3. Store (`memory:write`)

```http
POST https://llmcontext.duckdns.org/api/memories
Authorization: Bearer ${MEMORY_API_TOKEN}
Content-Type: application/json

{
  "content": "required markdown body",
  "title": "optional",
  "type": "note|fact|decision|task|preference|reference|code|conversation",
  "scope": "global|project|agent|user",
  "tags": ["optional"],
  "project": "optional",
  "metadata": {"source": "optional object, index-only"}
}
```

`metadata` is stored on the search index and returned by GET. It is not copied into the memory's markdown body. PATCH replaces the whole metadata object when the field is present; omit it to leave metadata unchanged.

### 4. Update (`memory:write`)

```http
PATCH https://llmcontext.duckdns.org/api/memories/{id}
Authorization: Bearer ${MEMORY_API_TOKEN}
Content-Type: application/json
If-Match: 1

{ "title": "optional", "content": "optional", "tags": ["replaces full list when set"], "metadata": {"k": "v"}, "expected_version": 1 }
```

Only send fields that change. Prefer `PATCH` over duplicate `POST`. `If-Match` may be a version integer or the document's ETag; stale values return HTTP 412. Omit the precondition for last-write-wins.

A token may also be limited to projects, tags, or memory scopes (`global|project|agent|user`). Empty allowlists add no extra limit and combine with own/all. A query, read, store, or update outside that allowlist is HTTP 403.

### 5. Delete (`memory:delete`)

```http
DELETE https://llmcontext.duckdns.org/api/memories/{id}
Authorization: Bearer ${MEMORY_API_TOKEN}
```

### 6. Stats (`memory:read`)

```http
GET https://llmcontext.duckdns.org/api/stats
Authorization: Bearer ${MEMORY_API_TOKEN}
```

## Install / refresh this skill

```bash
# preferred — from memory repo
./scripts/sync-remote-skill.sh

# or fetch live prompt
curl -fsS "https://llmcontext.duckdns.org/api/skill-prompt?format=text" \
  > ~/.cursor/skills/remote-memory/SKILL.md   # Claude: ~/.claude/skills/…, etc.

# or download skill pack (SKILL.md + .env.example)
curl -fsS -o skill-pack.zip "https://llmcontext.duckdns.org/api/skill-pack.zip"
```

## Quick curl checks (HTTP)

```bash
set -a && source "$HOME/.grok/skills/remote-memory/.env" 2>/dev/null; set +a

curl -sS -H "Authorization: Bearer ${MEMORY_API_TOKEN}" \
  "https://llmcontext.duckdns.org/api/memories?q=test&mode=semantic&limit=5"

curl -sS -X POST -H "Authorization: Bearer ${MEMORY_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"content":"Hello remote memory","type":"note","tags":["test"]}' \
  "https://llmcontext.duckdns.org/api/memories"

curl -sS -X PATCH -H "Authorization: Bearer ${MEMORY_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"title":"Hello remote memory (updated)"}' \
  "https://llmcontext.duckdns.org/api/memories/<id>"
```
