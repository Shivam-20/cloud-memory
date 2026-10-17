---
name: memory
description: >-
  Global, searchable memory for LLMs. Stores decisions, facts, preferences,
  notes, tasks, code, and references as portable .md files in Cloudflare R2,
  indexed in MongoDB Atlas for fast full-text search, so the same memory is
  readable and writable from every tool (Claude, Codex, Copilot, Cline, Roo,
  Kilocode, Continue, ZCode, ...). Use when the user wants to remember, recall,
  save for later, or persist information across sessions or projects — "remember
  this", "what did we decide", "do you recall".
license: MIT
metadata:
  category: productivity
---

# memory (Claude Code)

Global, cross-LLM memory. Each memory is a `.md` in **Cloudflare R2**, indexed
in **MongoDB Atlas** for full-text search. One shared backend = memory is
consistent across every tool.

## When to use

- "Remember this" / "save this" / "note this"
- "What did we decide about …?" / "do you recall …"
- Persist decisions, facts, preferences, references for future sessions or other agents
- Build a shared, searchable knowledge base

## Setup (once)

```bash
# 1. install the Python package
cd /path/to/skills/memory/server && pip install -e .

# 2. configure Mongo Atlas + R2 (interactive; tests both connections)
memory setup
memory setup --check        # verify

# 3. register the MCP server in Claude Code
claude mcp add memory -- python -m memory_mcp.server
claude mcp list
```

Full provisioning steps: [`../references/setup.md`](../references/setup.md).

## Tools (MCP)

| Tool | Purpose |
|---|---|
| `memory_store` | write `.md` to R2 + index in Mongo |
| `memory_search` | hybrid/semantic/keyword search → previews (`mode="semantic"`) |
| `memory_get` | full content (fetches from R2) |
| `memory_download` | raw `.md` or presigned URL |
| `memory_update` | edit fields (rewrites R2 + Mongo) |
| `memory_delete` | remove from both stores |
| `memory_list` | filtered browse, no full-text |
| `memory_stats` | counts by type/scope/project |

CLI mirrors each (`memory store`, `memory search`, …). Args/details:
[`../references/tools.md`](../references/tools.md), [`../references/cli.md`](../references/cli.md).

## Workflow

1. **Storing** — pick `type` (`note`/`fact`/`decision`/`task`/`preference`/
   `reference`/`code`/`conversation`), add `tags`, choose `scope`
   (`global` default, or `project`/`agent`/`user`). One idea per memory.
2. **Searching** — `memory_search(query="…", mode="hybrid")` returns previews.
   Use `mode="semantic"` for meaning, `mode="keyword"` for full-text. CLI:
   `memory search "…" --mode semantic`. Then `memory_get`/`memory_download`
   only for the best match.
3. **Maintaining** — `memory_update` (only changed fields), `memory_delete`,
   `memory_list`, `memory_stats`.

**Default scope `global`** unless a memory is truly project-specific. Global
memories are what make this useful across tools.

## Examples

```python
# store a decision
memory_store(
    content="Decided on JWT (RS256). Access 15m, refresh 30d.",
    title="Use JWT for stateless auth",
    type="decision", tags=["auth","backend"],
    scope="project", project="myapp", agent="claude",
)
# recall
memory_search(query="authentication strategy", mode="semantic")
memory_get(memory_id="abc123de")
```

## Install (global skill location)

```bash
mkdir -p ~/.claude/skills/memory
cp SKILL.md ~/.claude/skills/memory/SKILL.md
# references are optional but helpful:
cp -r ../references ~/.claude/skills/memory/references
```

Or use the installer: `./../restore.sh --global-only`.

## Defaults & rules

- Every memory = one `.md` (portable, downloadable).
- R2 bucket is **private**; downloads use presigned URLs (default 1h).
- `embedding` field reserved for Phase 2 semantic search (CF Workers AI, 768-dim; always null until then).
- Never echo raw secrets — `memory config show` masks them.

See [`../references/security.md`](../references/security.md).
