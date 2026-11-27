---
name: remote-memory
description: >-
  ALWAYS-ON global memory at https://llmcontext.duckdns.org. Use at session start, during work, and at
  end of every substantial task. Supports the hosted HTTP API (Bearer token) and
  remote HTTP MCP at /api/mcp/ (memory_store, memory_search, …). Recall
  preferences + relevant memory; store/update durable knowledge.
  Triggers: remember, recall, save, decision, preference, MCP, end of task.
---

# remote-memory — ALWAYS-ON skill

Use global memory on **every** session. Do **not** wait for the user to ask.
**Recall first** → work → **store/update** durable knowledge → **end-of-task checklist**.

## START HERE — pick your integration

| Mode | Best for | How you call it |
|------|----------|-----------------|
| **HTTP API** | Hosted server at `https://llmcontext.duckdns.org` | `curl` / `fetch` with `Authorization: Bearer …` |
| **Remote MCP** | MCP-over-HTTP clients | Streamable HTTP to `https://llmcontext.duckdns.org/api/mcp/` with the same Bearer token |

Both modes talk to this hosted service. Do **not** document or configure self-hosted backends from this skill.

### Path A — HTTP API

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

### Path B — Remote HTTP MCP

1. Prefer browser sign-in in clients that support OAuth: `claude mcp add --transport http memory https://llmcontext.duckdns.org/api/mcp/` then `/mcp` (or `claude mcp login memory`). No token to paste.
2. Otherwise use the same Bearer API token as Path A.
3. MCP endpoint: `https://llmcontext.duckdns.org/api/mcp/` (trailing slash required).
4. Header when using a token: `Authorization: Bearer <token>`
5. JSON-RPC methods: `initialize`, `tools/list`, `tools/call` with tool names below.

Example MCP client config:

```json
{
  "mcpServers": {
    "cloud_memory": {
      "type": "http",
      "url": "https://llmcontext.duckdns.org/api/mcp/",
      "headers": {
        "Authorization": "Bearer mem_tok_…"
      }
    }
  }
}
```

### MCP tools reference

| Tool | Purpose | When to use |
|------|---------|-------------|
| `memory_store` | Write a memory (markdown document + searchable index). Optional index-only `metadata` object. | User says remember/save, or you learn a durable fact/decision/preference. |
| `memory_search` | Search by meaning (semantic), keyword, or hybrid (default). Optional type/scope/tag filters; returns previews. | Session start, recall questions, before storing duplicates. Use mode=semantic for natural language. |
| `memory_get` | Fetch one memory's full markdown body. | A search preview matches — do not fetch every result. |
| `memory_update` | Patch fields on an existing memory, incl. `metadata`. | Correcting or extending an existing memory — prefer over duplicate store. |
| `memory_delete` | Remove a memory permanently. | User asks to forget/remove, or content is obsolete. |
| `memory_archive` | Soft-delete: hide from default list/search; content kept. | User wants a memory out of the way but possibly recoverable. |
| `memory_unarchive` | Restore an archived memory to the active set. | Recalling or reviving a previously archived memory. |
| `memory_list` | Browse/filter without full-text search. | Empty query browse by type, scope, or tags. |
| `memory_stats` | Counts by type, scope, and project. | Health check or overview questions. |
| `memory_download` | Download raw .md or a short-lived download URL. | User wants the portable file outside the agent. |

**MCP workflow:** `memory_search` → read previews → `memory_get` for the best match → `memory_update` if exists else `memory_store`.

**Search modes** (default `hybrid`):
- HTTP: `GET /api/memories?q=…&mode=hybrid|semantic|keyword`
- MCP: `memory_search(query="…", mode="semantic")`
- `hybrid` = keyword + meaning. `semantic` = meaning only. `keyword` = full-text only.

## Configuration

- **Base URL:** `https://llmcontext.duckdns.org` (env `MEMORY_API_BASE`)
- **MCP URL:** `https://llmcontext.duckdns.org/api/mcp/`
- **Auth:** `Authorization: Bearer <token>`
- Use the API token from env `MEMORY_API_TOKEN` (Bearer token issued in the memory admin UI → API Tokens).
- **JSON guide:** `https://llmcontext.duckdns.org/api/guide`
- **This prompt:** `https://llmcontext.duckdns.org/api/skill-prompt` · **Skill pack:** `https://llmcontext.duckdns.org/api/skill-pack.zip`

**Response envelope:** success `{"ok": true, ...}` · error `{"ok": false, "error": "..."}`.
**HTTP 401** → token missing/expired. **403** → missing scope or allowlist miss.

## ALWAYS-ON workflow (every session)

1. **Recall at start:**
   - HTTP: `GET /api/memories?type=preference&limit=20` and `GET /api/memories?q=<topic>&mode=hybrid&limit=20`
   - MCP: `memory_search` for preferences + topic (`mode=semantic` for natural language)
2. Show top **snippets**; fetch full body only when needed.
3. **During work** — store or update durable facts, decisions, preferences, tasks **same turn**.
4. **Search before store** — update existing memory instead of duplicating.
5. **Never** store secrets, passwords, API tokens, or private keys.

## End-of-task checklist (required)

After every substantial task:

1. **Update memory** — search first; then update or store (`decision` / `fact` / `preference` preferred).
2. **Refresh this skill** if needed: `curl -fsS "https://llmcontext.duckdns.org/api/skill-prompt?format=text" > …/remote-memory/SKILL.md`

## When to store / update

| Event | type | scope |
|-------|------|--------|
| User preference or standing rule | `preference` | `global` |
| Architecture / product choice + why | `decision` | global or project |
| Verified fact / env setup | `fact` | global or project |
| Open work item | `task` | project |
| PR review ledger / doc | `note` or `reference` | project |
| Reusable snippet | `code` | project |

Default scope **`global`** unless clearly project-specific.

## HTTP API operations

### 1. Search / list (`memory:read`)

```http
GET https://llmcontext.duckdns.org/api/memories?q={query}&mode=hybrid&type={optional}&scope={optional}&tag={optional}&project={optional}&agent={optional}&since={ISO}&limit=20
Authorization: Bearer ${MEMORY_API_TOKEN}
```

Pagination: `page`+`limit`, `skip`, or cursor `after=<next_cursor>` (list mode only).
Response includes `next_cursor` when `has_next` is true.

### 2. Get (`memory:read`)

```http
GET https://llmcontext.duckdns.org/api/memories/{id}
Authorization: Bearer ${MEMORY_API_TOKEN}
```

### 2b. Batch get (`memory:read`)

```http
POST https://llmcontext.duckdns.org/api/memories/batch
Authorization: Bearer ${MEMORY_API_TOKEN}
Content-Type: application/json

{ "ids": ["id-1", "id-2"] }
```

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

### 4. Update (`memory:write`)

```http
PATCH https://llmcontext.duckdns.org/api/memories/{id}
Authorization: Bearer ${MEMORY_API_TOKEN}
Content-Type: application/json

{ "title": "optional", "content": "optional", "tags": ["replaces full list when set"], "expected_version": 3 }
```

`expected_version` (or header `If-Match: <version>` / ETag) is compare-and-swap:
a stale write returns HTTP 412 instead of overwriting a newer version.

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

### 7. Lifecycle, history, links (`memory:write`, reads `memory:read`)

```http
POST https://llmcontext.duckdns.org/api/memories/{id}/archive          # soft-delete (content kept)
POST https://llmcontext.duckdns.org/api/memories/{id}/unarchive        # back to the active set
POST https://llmcontext.duckdns.org/api/memories/bulk-archive            # body: {"ids": [...]}
POST https://llmcontext.duckdns.org/api/memories/bulk-unarchive          # body: {"ids": [...]}
GET  https://llmcontext.duckdns.org/api/memories/{id}/history?limit=20 # past versions (metadata)
GET  https://llmcontext.duckdns.org/api/memories/{id}/history/1        # one version, with content
POST https://llmcontext.duckdns.org/api/memories/{id}/restore          # body: {"version": 1}
POST https://llmcontext.duckdns.org/api/memories/{id}/link             # body: {"related_id": "id"}
POST https://llmcontext.duckdns.org/api/memories/{id}/unlink           # body: {"related_id": "id"}
GET  https://llmcontext.duckdns.org/api/memories/{id}/related          # linked memories
GET  https://llmcontext.duckdns.org/api/graph                            # nodes + edges
GET  https://llmcontext.duckdns.org/api/memories/duplicates?threshold=0.9
POST https://llmcontext.duckdns.org/api/memories/merge                   # body: {"keep_id": "id", "merge_ids": ["id"]}
POST https://llmcontext.duckdns.org/api/memories/bulk-edit               # add_tags/remove_tags/scope/project by ids
GET  https://llmcontext.duckdns.org/api/tags
POST https://llmcontext.duckdns.org/api/tags/rename                      # body: {"from_tag": "a", "to_tag": "b"}
POST https://llmcontext.duckdns.org/api/tags/delete                      # body: {"tag": "a"}
```

All accept `Authorization: Bearer ${MEMORY_API_TOKEN}`; POST bodies are JSON.
`duplicates` needs an embedding provider; `merge` archives the merged memories.

## Quick curl checks

```bash
curl -sS -H "Authorization: Bearer ${MEMORY_API_TOKEN}" \
  "https://llmcontext.duckdns.org/api/memories?q=test&mode=semantic&limit=5"

curl -sS -X POST -H "Authorization: Bearer ${MEMORY_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"content":"Hello remote memory","type":"note","tags":["test"]}' \
  "https://llmcontext.duckdns.org/api/memories"
```
