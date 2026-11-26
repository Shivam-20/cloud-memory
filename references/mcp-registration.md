# Registering the memory MCP server

The server is a local **stdio** process: `python -m memory_mcp.server`
(console script: `memory-mcp`). After `memory setup`, register it once per
tool you use. Credentials are read from `~/.config/memory/creds.db` (SQLite)
or env vars at startup — you do **not** put secrets in the MCP config.

## Easy path: `memory mcp`

Register with every detected LLM tool in one command:

```bash
memory mcp install       # write the server entry into each detected tool's config
memory mcp status        # show which tools are detected / registered
memory mcp uninstall     # remove it everywhere
memory mcp list-tools    # show known tools + their config paths
memory mcp install --dry-run   # preview without writing
```

Detected tools: Claude Code, OpenAI Codex, Cursor, Continue, Cline, Roo,
Kilocode, and ZCode. Claude/Codex are registered via their own `mcp add`
CLI when installed; the rest are written directly into their config files.

The bundled `restore.sh --global-only` also auto-registers Claude + Codex;
the manual snippets below cover the rest.

> Convention: name the server **`memory`** so its tools appear as
> `memory_store`, `memory_search`, etc. (Some clients prefix the server name —
> e.g. `memory:memory_search`.)

## Claude Code

```bash
claude mcp add memory -- python -m memory_mcp.server
# verify
claude mcp list
```

Or in `~/.claude.json` (or project `.mcp.json`):

```json
{
  "mcpServers": {
    "memory": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "memory_mcp.server"]
    }
  }
}
```

## OpenAI Codex / Copilot CLI

```bash
codex mcp add memory -- python -m memory_mcp.server
```

Or in `~/.codex/config.toml`:

```toml
[mcp_servers.memory]
command = "python"
args = ["-m", "memory_mcp.server"]
# enable the MCP client if required by your codex build
```

## ZCode

User scope `~/.zcode/cli/config.json` (or workspace `<repo>/.zcode/config.json`):

```json
{
  "mcp": {
    "servers": {
      "memory": {
        "type": "stdio",
        "command": "python",
        "args": ["-m", "memory_mcp.server"],
        "enabled": true
      }
    }
  }
}
```

## Continue

`~/.continue/config.json`:

```json
{
  "experimental": {
    "modelContextProtocolServers": [
      {
        "transport": { "type": "stdio", "command": "python", "args": ["-m", "memory_mcp.server"] }
      }
    ]
  }
}
```

## Cline / Roo (VS Code)

`~/.config/Code/User/globalStorage/<extension>/cline_mcp_settings.json`
(Cline) or `roo_cline_mcp_settings.json` (Roo):

```json
{
  "mcpServers": {
    "memory": {
      "command": "python",
      "args": ["-m", "memory_mcp.server"],
      "env": {},
      "disabled": false,
      "autoApprove": []
    }
  }
}
```

## Kilocode

Add to `.kilocode/mcp.json` (or the Kilocode MCP settings UI):

```json
{
  "mcpServers": {
    "memory": { "command": "python", "args": ["-m", "memory_mcp.server"] }
  }
}
```

## Remote HTTP MCP (browser OAuth sign-in)

For a hosted server, register the MCP endpoint once and sign in with a browser —
no token to copy into a config file:

```bash
claude mcp add --transport http memory https://llmcontext.duckdns.org/api/mcp/
claude mcp login memory     # or run `/mcp` inside Claude Code
```

The client discovers the authorization server from the `401` response, registers
itself (loopback callback), opens the sign-in page, and receives a scoped OAuth
token automatically. On the sign-in page, you can authorize using either:
- **Credentials**: Admin username and password
- **API Token**: Paste an existing API token (`mem_...`) directly

Override discovery metadata in a client config when needed:

```json
{
  "mcpServers": {
    "memory": {
      "type": "http",
      "url": "https://llmcontext.duckdns.org/api/mcp/",
      "oauth": {
        "authServerMetadataUrl": "https://llmcontext.duckdns.org/.well-known/oauth-authorization-server"
      }
    }
  }
}
```

## Remote HTTP MCP (direct Token-only authentication)

If you prefer to bypass browser OAuth completely and authenticate directly with a persistent token:

```bash
claude mcp add --transport http memory https://llmcontext.duckdns.org/api/mcp/ --header "Authorization: Bearer <API_TOKEN>"
```

Or configure in `~/.claude.json` / `.mcp.json`:

```json
{
  "mcpServers": {
    "memory": {
      "type": "http",
      "url": "https://llmcontext.duckdns.org/api/mcp/",
      "headers": {
        "Authorization": "Bearer <API_TOKEN>"
      }
    }
  }
}
```

## Generic (any stdio MCP client)

```json
{
  "mcpServers": {
    "memory": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "memory_mcp.server"]
    }
  }
}
```

## Passing credentials via env (optional)

If a tool can't see `~/.config/memory/creds.db` / `config.toml` (e.g. sandboxed),
inject the env vars in the server definition:

```json
"env": {
  "MONGODB_URI": "...",
  "R2_ACCOUNT_ID": "...",
  "R2_ACCESS_KEY_ID": "...",
  "R2_SECRET_ACCESS_KEY": "...",
  "R2_BUCKET": "llm-memory"
}
```

Prefer the config file where possible — env vars in MCP configs are easy to
leak into screenshots/logs.

## Verifying

```bash
memory-mcp --help            # server runs
# from your LLM tool:
#   call memory_stats()  → should return {"total": ...}
```

If a tool doesn't list `memory_*` tools after registration, check:
1. `python -m memory_mcp.server` runs without error (config present).
2. The server name matches across tools (use `memory`).
3. The tool's MCP client is enabled (e.g. Codex `rmcp_client`, Continue
   experimental flag).
