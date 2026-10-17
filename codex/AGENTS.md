# memory (Codex / AGENTS.md)

Global, cross-LLM memory. Each memory is a `.md` in **Cloudflare R2**, indexed
in **MongoDB Atlas** for full-text search. One shared backend = consistent
memory across every tool.

## When to use

- "Remember this" / "save this" / "note this"
- "What did we decide about …?" / "do you recall …"
- Persist decisions, facts, preferences, references for future sessions or other agents
- Build a shared, searchable knowledge base

## Setup (once)

```bash
cd /path/to/skills/memory/server && pip install -e .
memory setup                       # Mongo Atlas + R2 credentials (interactive)
memory setup --check               # verify both connections
codex mcp add memory -- python -m memory_mcp.server
```

Enable the MCP client in Codex if required (e.g. `rmcp_client` in config.toml).
Full provisioning: `../references/setup.md`.

## Tools (MCP)

`memory_store`, `memory_search`, `memory_get`, `memory_download`,
`memory_update`, `memory_delete`, `memory_list`, `memory_stats`. CLI mirrors
each (`memory store`, `memory search`, …).

| Tool | Purpose |
|---|---|
| `memory_store` | write `.md` to R2 + index in Mongo |
| `memory_search` | hybrid/semantic/keyword search → previews (`mode="semantic"`) |
| `memory_get` / `memory_download` | full content / raw `.md` or presigned URL |
| `memory_update` / `memory_delete` | edit / remove (both stores) |
| `memory_list` / `memory_stats` | browse / counts |

Args/details: `../references/tools.md`, `../references/cli.md`.

## Workflow

1. **Storing** — pick `type` (`note`/`fact`/`decision`/`task`/`preference`/
   `reference`/`code`/`conversation`), add `tags`, choose `scope`
   (`global` default, or `project`/`agent`/`user`). One idea per memory.
2. **Searching** — `memory_search(query="…", mode="hybrid")` returns previews.
   `mode="semantic"` for meaning; CLI: `memory search "…" --mode semantic`.
   Then `memory_get`/`memory_download` for the match.
3. **Maintaining** — `memory_update` (only changed fields), `memory_delete`.

Default scope `global` unless truly project-specific — that's what makes
memories useful across tools.

## Examples

```python
memory_store(content="Decided on JWT (RS256). Access 15m, refresh 30d.",
             title="Use JWT for stateless auth", type="decision",
             tags=["auth","backend"], scope="project", project="myapp", agent="codex")
memory_search(query="authentication strategy", mode="semantic")
memory_get(memory_id="abc123de")
```

## Install (global skill location)

```bash
mkdir -p ~/.codex/skills/memory
cp AGENTS.md ~/.codex/skills/memory/AGENTS.md
```

Or use the installer: `./../restore.sh --global-only`.

## Defaults

- Every memory = one `.md` (portable, downloadable).
- R2 bucket **private**; downloads use presigned URLs (default 1h).
- `embedding` reserved for Phase 2 semantic search (CF Workers AI, 768-dim).
- Never echo raw secrets — `memory config show` masks them.

See `../references/security.md`.
