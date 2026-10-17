---
name: memory
description: >-
  Global, searchable memory for LLMs. Stores decisions, facts, preferences,
  notes, tasks, code, and references as .md files in Cloudflare R2, indexed in
  MongoDB Atlas for full-text search, shared across every tool. Use when the
  user wants to remember, recall, or persist information across sessions or
  projects.
license: MIT
---

# memory (Antigravity)

Global, cross-LLM memory. `.md` content in **Cloudflare R2**, indexed in
**MongoDB Atlas**. One shared backend → consistent memory across tools.

## When to use

- "Remember this" / "save this" / "what did we decide" / "do you recall"
- Persist decisions, facts, preferences, references across sessions/agents
- Build a shared, searchable knowledge base

## Setup (once)

```bash
cd /path/to/skills/memory/server && pip install -e .
memory setup                       # Mongo Atlas + R2 credentials (interactive)
memory setup --check
# register the MCP server (stdio):
#   command: python, args: ["-m", "memory_mcp.server"]
```

Details: `../references/setup.md`, `../references/mcp-registration.md`.

## Tools (MCP)

`memory_store`, `memory_search`, `memory_get`, `memory_download`,
`memory_update`, `memory_delete`, `memory_list`, `memory_stats`. CLI mirrors
each. Reference: `../references/tools.md`.

## Workflow

1. **Store** — `type` (`note`/`fact`/`decision`/`task`/`preference`/`reference`/
   `code`/`conversation`), `tags`, `scope` (`global` default). One idea per memory.
2. **Search** — previews first; `memory_get`/`memory_download` for full content.
3. **Maintain** — `memory_update` / `memory_delete`.

Default `scope=global` so memories work across tools.

## Examples

```python
memory_store(content="Use JWT (RS256). Access 15m, refresh 30d.",
             title="Use JWT for stateless auth", type="decision",
             tags=["auth"], scope="project", project="myapp", agent="antigravity")
memory_search(query="authentication", mode="semantic")
memory_get(memory_id="abc123de")
```

## Install (global skill location)

```bash
mkdir -p ~/.antigravity/skills/memory
cp SKILL.md ~/.antigravity/skills/memory/SKILL.md
```

Or: `./../restore.sh --global-only`.

## Defaults

- Every memory = one `.md` (portable, downloadable).
- R2 bucket **private**; downloads use presigned URLs (default 1h).
- `embedding` reserved for Phase 2 semantic search (CF Workers AI, 768-dim).
- Never echo raw secrets — `memory config show` masks them.

See `../references/security.md`.
