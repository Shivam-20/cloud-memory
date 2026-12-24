# memory

**One shared memory for every AI coding agent.**

Store decisions, facts, preferences, and notes once — recall them from Claude Code, Codex, Copilot CLI, Cline, Roo, Kilocode, Continue, Opencode, Antigravity, ZCode, or the CLI. Each memory is a portable Markdown file in **Cloudflare R2**, indexed for full-text search in **MongoDB Atlas**.

```bash
memory store --type decision --tag auth \
  --title "Use JWT for stateless auth" \
  --content "RS256. Access 15m, refresh 30d. Rejected opaque sessions."

memory search "authentication strategy"
memory search "how do we auth" --mode semantic
```

---

## Why this exists

Agent context is ephemeral. Decisions made in Claude disappear when you open Codex. Project conventions get re-explained every session.

`memory` gives you a **durable, searchable knowledge base** that every tool can read and write — same store, same IDs, same search.

| Without memory | With memory |
|---|---|
| Re-explain decisions every session | Search “auth strategy” → full decision + rationale |
| Knowledge locked in one tool’s chat | Claude stores → Codex recalls |
| Copy-paste notes into random files | One `.md` per memory, downloadable, shareable |

---

## Features

- **Cross-tool** — MCP server + CLI; works with major agent CLIs and IDE assistants
- **Browser sign-in for remote MCP** — built-in OAuth 2.1 for Claude Code and other MCP-over-HTTP clients; no API token to copy
- **Portable content** — every memory is a real `.md` file (YAML frontmatter + body) in R2
- **Fast search** — MongoDB `$text` with filters (type, tags, scope, project)
- **One-time setup** — `memory setup` wizard tests Atlas + R2 and writes a secure config
- **Private by default** — R2 bucket stays private; downloads use presigned URLs
- **Installer** — `./restore.sh` installs skill files and registers MCP across detected tools
- **v2-ready** — `embedding` field reserved for 768-dim Workers AI vectors + in-app cosine hybrid with `$text` (same schema; Vectorize/Atlas only at large scale)

---

## Architecture

Two stores, clean separation of concerns:

| Store | Role | Why |
|---|---|---|
| **Cloudflare R2** | Content — `memories/{id}.md` | Source of truth; portable, downloadable |
| **MongoDB Atlas** | Search index — metadata + full-text + `r2_key` | Fast search; snippets without fetching full files |

```
   Claude · Codex · Copilot · Cline · Roo · Continue · CLI · …
              │ MCP (stdio)              │ CLI
              └────────────┬─────────────┘
                           ▼
              ┌────────────────────────┐
              │  memory-mcp (Python)   │
              │  shared core           │
              └───────────┬────────────┘
                    ┌─────┴─────┐
                    ▼           ▼
              MongoDB Atlas   Cloudflare R2
              (search index)  (.md content)
```

**Write order:** R2 first, then Mongo (no orphan index if R2 fails).  
**Delete order:** Mongo first, then R2 (content preserved if index delete fails).

---

## Requirements

Choose one shape during `memory setup`:

| Mode | You need | `memory setup` validates |
|---|---|---|
| **Hosted** (remote API) | Python 3.10+, an account token from the hosted UI | `GET /api/memories?limit=1` with your Bearer token |
| **Self-hosted** | Python 3.10+, MongoDB Atlas, Cloudflare R2 | both connections **and** a store→search→get→delete round trip |

Detailed provisioning (self-hosted): [`references/setup.md`](references/setup.md)

---

## Install

```bash
# 1. Clone
git clone https://github.com/Shivam-20/memory.git
cd memory

# 2. Install server + CLI
cd server && pip install -e . && cd ..

# 3. Configure (pick "hosted" or "self-hosted" when prompted)
memory setup
# modern web UI (opens in your browser: light/dark, validation, memories browser):
memory setup --web     # or simply:  memory ui
# or the tkinter desktop GUI (needs python3-tk on Linux):
memory setup --gui

# 4. Verify
memory setup --check
memory config show    # secrets masked
```

Hosted mode only stores `MEMORY_API_BASE` + `MEMORY_API_TOKEN`; self-hosted mode
stores the Mongo/R2 credentials below. Config is saved to
`~/.config/memory/config.toml` (non-secret settings) and
`~/.config/memory/creds.db` (credentials, SQLite), both mode `0600`.
Env vars always override both files — see [`.env.example`](.env.example).

### Wire into your agents

**Option A — remote HTTP skill** (recommended when using the hosted UI at
`https://llmcontext.duckdns.org`). Agents call the API with curl/`fetch` and a
Bearer token — no local Mongo/R2 credentials required:

```bash
# Build skill (includes search / get / store / update / delete / stats)
# and sync into Claude, Grok, Codex, Cursor, etc.
./scripts/sync-remote-skill.sh
./scripts/sync-remote-skill.sh --list
./scripts/sync-remote-skill.sh --also-memory   # also overwrite legacy "memory" skill name

export MEMORY_API_BASE="https://llmcontext.duckdns.org"
export MEMORY_API_TOKEN="mem_tok_…"   # admin UI → API Tokens
# Remote MCP (Streamable HTTP): https://llmcontext.duckdns.org/api/mcp/
```

**Option B — local MCP skill** (stdio tools talking to Mongo + R2 on this machine):

```bash
# 1. Install the skill into every detected tool's global skills dir
#    (Claude Code, Codex, Copilot CLI, Opencode, Antigravity, ZCode,
#    Cline, Roo, Kilocode, Continue, Grok). Idempotent; see `./install.sh --help`.
./install.sh
./install.sh --list      # show what maps where / which tools are detected
./install.sh --force     # update already-installed copies

# 2. Register the MCP server for tools found on this machine
./restore.sh --global-only

# Or register manually (Claude Code example)
claude mcp add memory -- python -m memory_mcp.server
```

Full per-tool guide: [`references/mcp-registration.md`](references/mcp-registration.md).  
API token scopes: [`references/api-tokens.md`](references/api-tokens.md).

---

## Quick start

```bash
# Store
memory store \
  --type decision \
  --tag auth --tag backend \
  --title "Use JWT for stateless auth" \
  --content "Decided on JWT (RS256). Access 15m, refresh 30d. \
Rotation every 90d. Rejected opaque session IDs (stateful)." \
  --scope project --project myapp --agent claude

# Search (previews + snippets)
memory search "authentication strategy"
memory search "how do we auth" --mode semantic
memory search "" --tag auth --scope project

# Full content / download
memory get <id>
memory download <id> --out decision.md
memory download <id> --url          # presigned URL (default TTL 1h)

# Browse & maintain
memory list --type decision --limit 20
memory update <id> --tag security
memory delete <id>
memory stats
```

---

## CLI & MCP tools

Both surfaces share the same core. CLI for humans; MCP for live agents.

| MCP tool | CLI | Purpose |
|---|---|---|
| `memory_store` | `memory store` | Write `.md` to R2 + index in Mongo |
| `memory_search` | `memory search [--mode hybrid\|semantic\|keyword]` | Hybrid / semantic / keyword search → previews |
| `memory_get` | `memory get <id>` | Full content (fetch from R2) |
| `memory_download` | `memory download <id>` | Raw `.md` or presigned URL |
| `memory_update` | `memory update <id>` | Patch fields; rewrite R2 + Mongo |
| `memory_delete` | `memory delete <id>` | Remove from both stores |
| `memory_list` | `memory list` | Filtered browse (no full-text) |
| `memory_stats` | `memory stats` | Counts by type / scope / project |

CLI-only: `memory setup`, `memory config show`, `memory config path`, `memory ui`.

Full args: [`references/tools.md`](references/tools.md) · [`references/cli.md`](references/cli.md)

---

## Setup UIs

Three ways to enter and test your credentials — all write the same
`~/.config/memory/config.toml` + `~/.config/memory/creds.db`:

| Command | What it is | When to use |
|---|---|---|
| `memory setup` | Terminal wizard (`rich` prompts) | SSH / headless / CI |
| `memory setup --web` · `memory ui` | **Modern web UI** — opens in your default browser (light/dark, live validation, connection tests, memories browser) | Recommended for desktop |
| `memory setup --gui` | Tkinter desktop window | Fallback if a browser isn't available (needs `python3-tk` on Linux) |

The web UI runs a localhost-only FastAPI server (no auth — same trust model
as the desktop GUI) and auto-opens your browser:

```bash
memory ui                      # auto-pick a free port, open browser
memory ui --port 8080          # use a specific port
memory ui --no-browser         # just print the URL (SSH tunnel, etc.)
```

It has tabs for **Configure**, **Memories**, **Tokens**, **Audit**, **Skill**, and **Help**.
For UI redesign work, preview the static mockup at **`/sample`** after starting
`memory ui` — see [`references/ui-improvement-plan.md`](references/ui-improvement-plan.md).

---

## Memory model

**Types:** `note` · `fact` · `decision` · `task` · `preference` · `reference` · `code` · `conversation`  
**Scopes:** `global` (default) · `project` · `agent` · `user`

**R2 object** `memories/{id}.md`:

```markdown
---
id: 66b1…
type: decision
tags: [auth, backend]
scope: project
project: myapp
agent: claude
created_at: 2026-08-04T12:00:00Z
---
# Use JWT for stateless auth

Decided on JWT (RS256). Access 15m, refresh 30d. ...
```

**Mongo index doc** (searchable): `content`, `title`, `type`, `tags`, `scope`, `project`, `agent`, `owner`, `r2_key`, timestamps, index-only `archived_at`, reserved `embedding` (768-dim, Phase 2).

Schema details: [`references/schema.md`](references/schema.md)

### Good practice

- **One memory = one idea** — split compound captures
- Prefer **`global`** unless the memory is truly project- or agent-specific
- Tag for recall (`auth`, `deploy`, `api-design`)
- Set `--agent` so writes are traceable across tools

---

## Supported tools

| Tool | Skill / instructions | MCP |
|---|---|---|
| Claude Code | `claude/` | `claude mcp add` / `restore.sh` |
| Codex | `codex/` | config / `restore.sh` |
| Copilot CLI | `copilot/` | `restore.sh` |
| Cline | `cline/` | see mcp-registration |
| Roo | `roo/` | see mcp-registration |
| Kilocode | `kilocode/` | see mcp-registration |
| Continue | `continue/` | config snippet |
| Opencode | `opencode/` | see mcp-registration |
| Antigravity | `antigravity/` | see mcp-registration |
| ZCode / agents | `SKILL.md`, `agents/` | MCP dependency in yaml |

---

## Project layout

```
memory/
├── SKILL.md                 # Canonical skill doc (triggers + workflow)
├── agents/openai.yaml       # Agent UI metadata + MCP dependency
├── restore.sh               # Global skill install + MCP registration
├── .env.example             # Env-var template (no secrets)
├── server/                  # Python package: MCP + CLI + core
│   ├── memory_mcp/
│   │   ├── store.py         # Mongo + R2 CRUD + search
│   │   ├── server.py        # FastMCP (8 tools)
│   │   ├── cli.py           # Typer CLI
│   │   ├── setup_wizard.py  # Interactive terminal setup
│   │   ├── setup_gui.py     # Tkinter desktop GUI (--gui)
│   │   ├── web/             # Modern web UI (--web / ui): FastAPI + SPA
│   │   ├── r2.py            # S3-compatible R2 client
│   │   ├── schema.py        # Types, indexes, frontmatter
│   │   └── config.py        # env → config.toml + creds.db (SQLite) resolution
│   ├── tests/
│   └── pyproject.toml
├── scripts/
│   ├── memory.py            # Thin shim → python -m memory_mcp.cli
│   └── memctl.sh
├── references/              # Deep docs (read on demand)
└── <per-tool dirs>/         # claude, codex, copilot, …
```

---

## Configuration & security

| Source | Priority |
|---|---|
| Environment variables (`MONGODB_*`, `R2_*`) | Highest — override files |
| `~/.config/memory/creds.db` | SQLite credential store (secrets) |
| `~/.config/memory/config.toml` | Non-secret settings, written by `memory setup` |
| Built-in defaults | DB/collection/bucket names |

- Config file is `chmod 0600`; never commit secrets
- R2 is **private** by default; use `memory download --url` for temporary access
- Set `R2_PUBLIC_BASE` only if you intentionally expose a public/custom domain
- `memory config show` masks credentials

More: [`references/security.md`](references/security.md)

---

## Documentation

| Doc | Contents |
|---|---|
| [`references/setup.md`](references/setup.md) | Atlas + R2 provisioning, wizard walkthrough |
| [`references/r2.md`](references/r2.md) | Bucket, tokens, endpoints, presigned URLs |
| [`references/tools.md`](references/tools.md) | Full MCP tool catalog |
| [`references/cli.md`](references/cli.md) | CLI reference |
| [`references/schema.md`](references/schema.md) | v1 schema + Phase 2 embedding field |
| [`references/roadmap.md`](references/roadmap.md) | Phased feature roadmap (canonical) |
| [`references/semantic-search-plan.md`](references/semantic-search-plan.md) | Locked semantic-search design |
| [`references/mcp-registration.md`](references/mcp-registration.md) | Per-tool MCP wiring |
| [`references/security.md`](references/security.md) | Secrets, ACLs, scope rules |
| [`references/deploy-oci.md`](references/deploy-oci.md) | OCI production deploy (agents + git flow) |
| [`server/README.md`](server/README.md) | Package-level install notes |

---

## Roadmap

Canonical order and locked decisions: [`references/roadmap.md`](references/roadmap.md).

| Version | Status | Scope |
|---|---|---|
| **v1** (current) | ✅ | R2 content + Mongo full-text/tag/scope search; CLI + MCP; setup wizard; multi-tool install; archive lifecycle; token `own`/`all` scoping |
| **Phase 2 semantic search** | 🔲 | Cloudflare Workers AI `@cf/baai/bge-base-en-v1.5` (**768-dim**) in the existing `embedding` field; in-app cosine hybrid with `$text`. M0 Atlas stays the search index. |

---

## Development

```bash
cd server
pip install -e ".[test]"
pytest
```

---

## License

[MIT](LICENSE) — free to use, modify, and distribute.

### Context and workspace review

Use `memory context "your task" --workspace alpha` for a cited brief, or bind the checkout with `memory workspace-bind alpha`. MCP clients can call `memory_context`, save reviewed checkpoints with `memory_handoff_save`, and resume them in another client using the same principal. [Setup and workflows](references/continuity.md).

The web UI's Workspace review opens context, handoffs, quality queues, capture drafts, daily reports and protected collaboration. These use the current session's permissions. [Release verification and configuration](references/production-readiness.md) cover background digest generation, bounded opt-in reranking, native capture clients and protected-data recovery.

Private records and derived summaries use separate access-controlled storage. Use the [encrypted operator backup](references/system-backup.md) for complete recovery. Ordinary ZIP and Markdown exports cover ordinary memories.
