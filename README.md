# memory

A cross-LLM **global memory** skill. Every LLM tool — ZCode, Claude Code, Codex, Copilot CLI, Cline, Roo, Kilocode, Continue, Antigravity, Opencode — stores and recalls memory in **one shared, searchable store**, accessible from anywhere.

## How it works

Two backing stores, cleanly separated:

| Store | Role | Why |
|---|---|---|
| **Cloudflare R2** | **Content store** — every memory is a `.md` file at `memories/{id}.md` | Source of truth; portable, downloadable, shareable |
| **MongoDB Atlas** | **Search index** — one Mongo doc per memory with full-text + metadata + `r2_key` pointer | Fast search; snippets in results; full content fetched from R2 on demand |

A small **Python MCP server + CLI** (one shared core) are thin clients each tool spawns locally. Because every client talks to the same Atlas DB + the same R2 bucket, memory is **global and consistent everywhere**.

```
        ┌───────────────────────────────────────────────────────┐
        │  Any LLM tool (Claude / Codex / ZCode / Cline / ...)   │
        └───────────────┬───────────────────────┬───────────────┘
                        │ MCP (live)            │ CLI (manual)
                        ▼                       ▼
                 ┌─────────────────────────────────────┐
                 │   memory MCP server + CLI (Python)   │
                 │            shared core                │
                 └──────────┬──────────────────┬────────┘
                            │                  │
                            ▼                  ▼
                ┌───────────────────┐  ┌───────────────────┐
                │   MongoDB Atlas    │  │  Cloudflare R2    │
                │ search index       │  │ content (.md)     │
                └───────────────────┘  └───────────────────┘
```

## Quickstart

```bash
# 1. Install the Python package (server + CLI share one core)
cd memory/server
pip install -e .

# 2. Provision credentials (interactive wizard; tests both connections)
memory setup

# 3. Store and search memory
memory store --type decision --tag auth --tag backend \
  --title "Use JWT for stateless auth" \
  --content "Decided on JWT (RS256). Access 15m, refresh 30d. ..."
memory search "authentication strategy"
memory download <id>            # fetch the .md from R2

# 4. Register the MCP server in your LLM tool(s) — see references/mcp-registration.md
#    or run the installer:
./restore.sh --global-only
```

## What lives where

```
memory/
├── SKILL.md                 # canonical skill doc (ZCode-native; primary trigger doc)
├── agents/openai.yaml       # agent UI metadata + MCP dependency declaration
├── restore.sh               # installer: global skill per tool + MCP registration
├── server/                  # Python: MCP server + CLI + shared core
│   ├── memory_mcp/
│   │   ├── config.py        #   credential resolution (env → config.toml → defaults)
│   │   ├── schema.py        #   doc schema, enums, index DDL, R2 key scheme, frontmatter
│   │   ├── r2.py            #   R2/S3 client (boto3): put/get/delete/presign/head
│   │   ├── store.py         #   CORE: Mongo index + R2 content CRUD + search
│   │   ├── setup_wizard.py  #   interactive `memory setup` + connection tests
│   │   ├── server.py        #   FastMCP server (8 tools)
│   │   ├── cli.py           #   typer CLI (setup + 8 memory commands)
│   │   └── __main__.py
│   └── tests/
├── scripts/memory.py        # thin shim → `python -m memory_mcp.cli`
├── references/              # progressive-disclosure detail (read on demand)
│   ├── setup.md             #   Atlas + R2 provisioning, `memory setup` walkthrough
│   ├── r2.md                #   bucket, API token, endpoint, presigned URLs
│   ├── tools.md             #   full MCP tool catalog w/ args + examples
│   ├── cli.md               #   CLI command reference
│   ├── schema.md            #   v1 schema + indexes + v2 vector roadmap
│   ├── mcp-registration.md  #   register the server in each LLM tool
│   └── security.md          #   config.toml perms, secrets, bucket ACL, scope rules
└── <per-LLM dirs>           # claude/ codex/ copilot/ kilocode/ cline/ roo/ continue/ antigravity/ opencode/
```

## Memory model (v1)

Every memory is one `.md` file in R2, indexed by one Mongo doc:

**Mongo index doc** (searchable):
```python
{
  "_id": ObjectId,
  "r2_key": "memories/{_id}.md",   # pointer to R2 object
  "content": "...",                # searchable body (Mongo $text)
  "title": "...", "type": "decision", "tags": ["auth","backend"],
  "scope": "project", "project": "myapp", "agent": "claude",
  "source": None, "metadata": {},
  "r2_etag": "...", "bytes": 1234,
  "embedding": None,               # RESERVED for v2 vector search
  "created_at": ..., "updated_at": ..., "expires_at": None,
}
```
**R2 object** `memories/{id}.md` (canonical, downloadable):
```markdown
---
id: <_id>
type: decision
tags: [auth, backend]
scope: project
project: myapp
agent: claude
created_at: 2026-08-04T...
---
# Use JWT for stateless auth

Decided on JWT (RS256). Access 15m, refresh 30d. ...
```

## Roadmap

- **v1 (this build):** document store + full-text/tag/scope search; R2 content; CLI + MCP server; interactive setup wizard; per-LLM instruction files.
- **v2 (designed-in):** embeddings via hosted API (OpenAI/Voyage/Cohere) on `store`; Atlas `$vectorSearch`; hybrid search. The `embedding` field is already reserved — no migration needed.

## License

MIT
