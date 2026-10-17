# memory (Kilocode project rules)

Global, cross-LLM memory. `.md` content in **Cloudflare R2**, indexed in
**MongoDB Atlas**. One shared backend → consistent memory across every tool.

## When to use

- "Remember this" / "save this" / "what did we decide" / "do you recall"
- Persist decisions, facts, preferences, references across sessions/agents
- Build a shared, searchable knowledge base

## Setup (once)

```bash
cd /path/to/skills/memory/server && pip install -e .
memory setup                       # Mongo Atlas + R2 credentials (interactive)
memory setup --check
# register the MCP server in Kilocode (MCP settings or .kilocode/mcp.json):
#   { "mcpServers": { "memory": { "command": "python", "args": ["-m", "memory_mcp.server"] } } }
```

Details: `../references/setup.md`, `../references/mcp-registration.md`.

## Tools (MCP)

`memory_store`, `memory_search`, `memory_get`, `memory_download`,
`memory_update`, `memory_delete`, `memory_list`, `memory_stats`. CLI mirrors
each. Reference: `../references/tools.md`.

## Workflow

1. **Store** — `type` (`note`/`fact`/`decision`/`task`/`preference`/`reference`/
   `code`/`conversation`), `tags`, `scope` (`global` default, or `project`/
   `agent`/`user`). One idea per memory.
2. **Search** — previews first; `memory_get`/`memory_download` for full content.
3. **Maintain** — `memory_update` (changed fields only) / `memory_delete`.

Default `scope=global` so memories work across tools.

## Examples

```python
memory_store(content="Use JWT (RS256). Access 15m, refresh 30d.",
             title="Use JWT for stateless auth", type="decision",
             tags=["auth"], scope="project", project="myapp", agent="kilocode")
memory_search(query="authentication", mode="semantic")
memory_get(memory_id="abc123de")
```

## Install

Drop this file into `.kilocode/rules/memory.md` (project) or the Kilocode
global rules dir. Use `./../restore.sh --global-only` to automate.

## Defaults

- Every memory = one `.md` (portable, downloadable).
- R2 bucket **private**; downloads use presigned URLs (default 1h).
- `embedding` reserved for Phase 2 semantic search (CF Workers AI, 768-dim).
- Never echo raw secrets — `memory config show` masks them.

See `../references/security.md`.
