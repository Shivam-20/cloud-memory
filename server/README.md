# memory-mcp (server)

Python package providing the **MCP server** and **CLI** for the `memory` skill. One shared core talks to **MongoDB Atlas** (search index) and **Cloudflare R2** (`.md` content store).

## Install

```bash
cd server
pip install -e .
```

This exposes two console scripts:

| Command | What |
|---|---|
| `memory` | Interactive CLI — `setup`, `store`, `search`, `get`, `download`, ... |
| `memory-mcp` | stdio MCP server exposing the same operations as tools |

## First run

```bash
memory setup      # interactive wizard: Mongo + R2 creds → tests both → saves config
memory store --title "Hello" --content "first memory" --type note
memory search "hello"
```

See [`../references/cli.md`](../references/cli.md) and [`../references/setup.md`](../references/setup.md) for details.
