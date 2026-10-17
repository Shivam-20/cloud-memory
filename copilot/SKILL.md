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

# memory (GitHub Copilot CLI)

Global, cross-LLM memory. `.md` content in **Cloudflare R2**, indexed in
**MongoDB Atlas**. Shared backend → consistent memory across tools.

## When to use

- "Remember this" / "save this" / "what did we decide" / "do you recall"
- Persist decisions, facts, preferences, references for later
- Build a shared, searchable knowledge base across agents

## Setup (once)

```bash
cd /path/to/skills/memory/server && pip install -e .
memory setup                       # Mongo Atlas + R2 credentials
memory setup --check
# register the MCP server (Copilot CLI shares the codex skills dir):
codex mcp add memory -- python -m memory_mcp.server
```

Details: `../references/setup.md`, `../references/mcp-registration.md`.

## Tools (MCP)

`memory_store`, `memory_search`, `memory_get`, `memory_download`,
`memory_update`, `memory_delete`, `memory_list`, `memory_stats` (CLI mirrors
each). Full reference: `../references/tools.md`.

## Workflow

1. **Store** — `type` (`note`/`fact`/`decision`/`task`/`preference`/`reference`/
   `code`/`conversation`), `tags`, `scope` (`global` default).
2. **Search** — previews first, then `memory_get`/`memory_download` for content.
3. **Maintain** — `memory_update` / `memory_delete`.

Default `scope=global` so memories work across tools.

## Examples

```python
memory_store(content="Use JWT (RS256). Access 15m, refresh 30d.",
             title="Use JWT for stateless auth", type="decision",
             tags=["auth"], scope="project", project="myapp", agent="copilot")
memory_search(query="authentication", mode="semantic")
```

## Install (global skill location)

```bash
mkdir -p ~/.codex/skills/memory
cp SKILL.md ~/.codex/skills/memory/SKILL.md
```

Or: `./../restore.sh --global-only`.

See `../references/security.md` for credential/bucket guidance.
