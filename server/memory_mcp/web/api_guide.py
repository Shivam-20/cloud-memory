"""Public API guide + LLM skill-install prompt for the hosted memory HTTP API.

Used by:
  - GET /api/guide  — machine-readable docs (auth, endpoints, request/response)
  - GET /api/skill-prompt — ready-to-paste prompt that teaches an LLM to use this API
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


MEMORY_TYPES = [
    "note",
    "fact",
    "decision",
    "task",
    "preference",
    "reference",
    "code",
    "conversation",
]
MEMORY_SCOPES = ["global", "project", "agent", "user"]

SCOPES_DOC = [
    {
        "scope": "memory:read",
        "allows": [
            "GET /api/memories",
            "GET /api/memories/{id}",
            "GET /api/stats",
            "GET /api/guide",
            "GET /api/skill-prompt",
        ],
    },
    {
        "scope": "memory:write",
        "allows": [
            "POST /api/memories",
            "PATCH /api/memories/{id}",
            "POST /api/memories/{id}/archive",
            "POST /api/memories/{id}/unarchive",
            "POST /api/memories/bulk-archive",
            "POST /api/memories/bulk-unarchive",
        ],
    },
    {
        "scope": "memory:delete",
        "allows": [
            "DELETE /api/memories/{id}",
            "POST /api/memories/bulk-delete",
            "POST /api/memories/purge-archived",
        ],
    },
]

# Token "memory access" visibility (independent of read/write/delete scopes).
MEMORY_ACCESS_DOC = [
    {
        "value": "own",
        "default": True,
        "meaning": "Token is restricted to memories it created (owner == token id). Default.",
    },
    {
        "value": "all",
        "default": False,
        "meaning": "Token can see every memory (subject to its read/write/delete scopes).",
    },
]

# Extra allowlists on a token. Empty means no extra limit. They AND with memory_access.
TOKEN_LIMITS_DOC = {
    "allowed_projects": "Optional project names. The token only sees and writes those projects.",
    "allowed_tags": "Optional tags. A memory matches if it has any listed tag (OR).",
    "allowed_memory_scopes": "Optional memory scopes: global, project, agent, user.",
    "empty": "Omit or send [] for no extra limit. Admin cookie sessions are not limited.",
    "forbidden": (
        "Asking for a project, scope, or tag outside the allowlist is HTTP 403. "
        "Storing or updating into a disallowed project, scope, or tag set is HTTP 403. "
        "Get, batch, delete, and archive of a memory outside the allowlist is HTTP 403."
    ),
}

MCP_SERVER = {
    "name": "memory",
    "transport": "stdio",
    "command": "python",
    "args": ["-m", "memory_mcp.server"],
    "console_script": "memory-mcp",
}

MCP_TOOLS = [
    {
        "name": "memory_store",
        "cli": "memory store",
        "purpose": "Write a memory (markdown document + searchable index). Optional index-only `metadata` object.",
        "when": "User says remember/save, or you learn a durable fact/decision/preference.",
    },
    {
        "name": "memory_search",
        "cli": "memory search [--mode hybrid|semantic|keyword]",
        "purpose": "Search by meaning (semantic), keyword, or hybrid (default). Optional type/scope/tag filters; returns previews.",
        "when": "Session start, recall questions, before storing duplicates. Use mode=semantic when the query is natural language.",
    },
    {
        "name": "memory_get",
        "cli": "memory get <id>",
        "purpose": "Fetch one memory's full markdown body.",
        "when": "A search preview matches — do not fetch every result.",
    },
    {
        "name": "memory_update",
        "cli": "memory update <id>",
        "purpose": "Patch fields on an existing memory, incl. `metadata`.",
        "when": "Correcting or extending an existing memory — prefer over duplicate POST/store.",
    },
    {
        "name": "memory_delete",
        "cli": "memory delete <id>",
        "purpose": "Remove a memory permanently.",
        "when": "User asks to forget/remove, or content is obsolete.",
    },
    {
        "name": "memory_archive",
        "cli": "memory archive <id>",
        "purpose": "Soft-delete: hide from default list/search; content kept.",
        "when": "User wants a memory out of the way but possibly recoverable.",
    },
    {
        "name": "memory_unarchive",
        "cli": "memory unarchive <id>",
        "purpose": "Restore an archived memory to the active set.",
        "when": "Recalling or reviving a previously archived memory.",
    },
    {
        "name": "memory_list",
        "cli": "memory list",
        "purpose": "Browse/filter without full-text search.",
        "when": "Empty query browse by type, scope, or tags.",
    },
    {
        "name": "memory_stats",
        "cli": "memory stats",
        "purpose": "Counts by type, scope, and project.",
        "when": "Health check after MCP install, or overview questions.",
    },
    {
        "name": "memory_download",
        "cli": "memory download <id>",
        "purpose": "Download raw .md or presigned URL.",
        "when": "User wants the portable file outside the agent.",
    },
]


def _mcp_setup_block() -> Dict[str, Any]:
    """Machine-readable MCP install reference for GET /api/guide."""
    generic = {
        "mcpServers": {
            MCP_SERVER["name"]: {
                "type": MCP_SERVER["transport"],
                "command": MCP_SERVER["command"],
                "args": MCP_SERVER["args"],
            }
        }
    }
    return {
        "server": MCP_SERVER,
        "prerequisites": [
            "Install package: cd <memory-repo>/server && pip install -e .",
            "Configure backends: memory setup (MongoDB Atlas + Cloudflare R2; tests both)",
            "Verify: memory setup --check",
        ],
        "install": {
            "auto_all_tools": "memory mcp install",
            "status": "memory mcp status",
            "uninstall": "memory mcp uninstall",
            "list_tools": "memory mcp list-tools",
            "dry_run": "memory mcp install --dry-run",
            "note": (
                "memory setup registers MCP automatically by default (--mcp). "
                "Credentials live in ~/.config/memory/creds.db — do not put secrets in mcp.json."
            ),
        },
        "tools": MCP_TOOLS,
        "verify": [
            "Run: python -m memory_mcp.server (should start without error)",
            "From your agent: call memory_stats() → expect ok + counts",
            "If tools missing: memory mcp status, then memory mcp install",
        ],
        "per_tool": {
            "cursor": {
                "config_file": "~/.cursor/mcp.json",
                "snippet": generic,
            },
            "claude_code": {
                "cli": "claude mcp add memory -- python -m memory_mcp.server",
                "config_file": "~/.claude.json",
                "snippet": generic,
            },
            "codex": {
                "cli": "codex mcp add memory -- python -m memory_mcp.server",
                "config_file": "~/.codex/config.toml",
                "toml": (
                    '[mcp_servers.memory]\n'
                    'command = "python"\n'
                    'args = ["-m", "memory_mcp.server"]\n'
                ),
            },
            "generic_stdio": {"snippet": generic},
        },
    }


def _llm_quickstart_block(base: str) -> Dict[str, Any]:
    """Step-by-step paths for LLM agents reading GET /api/guide."""
    return {
        "summary": (
            "Two ways to use memory: (A) local MCP tools in your IDE/agent, or "
            "(B) remote HTTP API with a Bearer token. Both talk to the same memory service."
        ),
        "choose": {
            "use_mcp_when": [
                "You run the memory Python package on the same machine as the agent",
                "Your tool supports MCP (Cursor, Claude Code, Codex, Continue, Cline, …)",
                "You want native tool calls (memory_store, memory_search, …)",
            ],
            "use_http_when": [
                "You use a hosted memory server (this base URL)",
                "The agent can run curl/fetch but not local MCP",
                "You issued an API token from the admin UI",
            ],
        },
        "path_a_mcp": [
            "pip install -e <memory-repo>/server",
            "memory setup  # wizard: Mongo URI + R2 keys; tests connections",
            "memory mcp install  # writes server entry for Cursor, Claude, Codex, …",
            "memory mcp status  # confirm Registered ✓",
            "In agent: memory_search(query='…', mode='hybrid') then memory_get(id) if needed; use mode='semantic' for meaning",
        ],
        "path_b_http": [
            f"Open admin UI → API Tokens → Create token (scopes: memory:read, memory:write, …)",
            f"export MEMORY_API_BASE={base}",
            "export MEMORY_API_TOKEN=mem_tok_…  # copy secret once",
            f'curl -H "Authorization: Bearer $MEMORY_API_TOKEN" "{base}/api/memories?limit=5"',
            f"Install skill: GET {base}/api/skill-prompt?format=text → skills/remote-memory/SKILL.md",
        ],
        "llm_rules": [
            "Recall at session start: search preferences + topic before answering.",
            "Store proactively when user states a durable fact, decision, or preference.",
            "Search before store — PATCH/update existing memory instead of duplicating.",
            "Never store secrets, passwords, API tokens, or private keys.",
            "List/search responses use rows[] (not memories/results); pagination: page, limit, total.",
        ],
        "resources": {
            "skill_prompt": f"{base}/api/skill-prompt",
            "skill_prompt_text": f"{base}/api/skill-prompt?format=text",
            "skill_pack_zip": f"{base}/api/skill-pack.zip",
            "this_guide": f"{base}/api/guide",
            "openapi": f"{base}/openapi.json",
        },
    }


def build_api_guide(base_url: str) -> Dict[str, Any]:
    """Structured API reference for humans and LLM tools."""
    base = (base_url or "").rstrip("/")
    return {
        "name": "memory HTTP API",
        "version": "1",
        "base_url": base,
        "description": (
            "Global searchable memory for LLMs. Memories are markdown documents "
            "with a searchable index. Clients "
            "authenticate with a Bearer API token issued in the admin UI."
        ),
        "auth": {
            "type": "http",
            "scheme": "bearer",
            "header": "Authorization: Bearer <token>",
            "token_format": "mem_tok_<id>_<secret>",
            "how_to_get_token": (
                "Sign in to the web UI as admin → API Tokens tab → Create token "
                "(choose scopes; secret is shown once)."
            ),
            "scopes": SCOPES_DOC,
            "errors": {
                "401": "Missing/invalid/expired/revoked token",
                "403": (
                    "Valid token but missing required scope, admin-only route, "
                    "or a project/tag/memory-scope outside the token allowlist"
                ),
            },
            "admin_only": [
                "/api/config*",
                "/api/test",
                "/api/tokens*",
                "/api/audit*",
                "/api/schema",
                "/api/derive-endpoint",
            ],
            "public_no_auth": [
                "/api/health",
                "/api/login",
                "/api/me",
                "/api/guide",
                "/api/skill-prompt",
                "/openapi.json",
                "/docs",
                "/redoc",
            ],
        },
        "envelope": {
            "success": {"ok": True, "...": "endpoint-specific fields"},
            "error": {"ok": False, "error": "human-readable message"},
        },
        "memory_types": MEMORY_TYPES,
        "memory_scopes": MEMORY_SCOPES,
        "memory_access": MEMORY_ACCESS_DOC,
        "token_limits": TOKEN_LIMITS_DOC,
        "llm_quickstart": _llm_quickstart_block(base),
        "mcp": _mcp_setup_block(),
        "openapi": f"{base}/openapi.json",
        "swagger_ui": f"{base}/docs",
        "redoc": f"{base}/redoc",
        "skill_prompt": f"{base}/api/skill-prompt",
        "skill_pack": f"{base}/api/skill-pack.zip",
        "endpoints": _endpoints(base),
        "quickstart": {
            "env": {
                "MEMORY_API_BASE": base,
                "MEMORY_API_TOKEN": "mem_tok_… (from API Tokens tab)",
            },
            "search": (
                f'curl -sS -H "Authorization: Bearer $MEMORY_API_TOKEN" '
                f'"{base}/api/memories?q=authentication&mode=hybrid&limit=10&page=1"'
            ),
            "store": (
                f"curl -sS -X POST -H \"Authorization: Bearer $MEMORY_API_TOKEN\" "
                f"-H 'Content-Type: application/json' "
                f"-d '{{\"title\":\"Use JWT\",\"type\":\"decision\","
                f"\"content\":\"RS256 for APIs\",\"tags\":[\"auth\"]}}' "
                f'"{base}/api/memories"'
            ),
            "update": (
                f"curl -sS -X PATCH -H \"Authorization: Bearer $MEMORY_API_TOKEN\" "
                f"-H 'Content-Type: application/json' "
                f"-d '{{\"title\":\"Use JWT (updated)\","
                f"\"content\":\"RS256; access 15m\"}}' "
                f'"{base}/api/memories/<id>"'
            ),
        },
    }


def _endpoints(base: str) -> List[Dict[str, Any]]:
    b = base
    return [
        {
            "method": "GET",
            "path": "/api/health",
            "auth": None,
            "use": "Liveness probe.",
            "request": {"query": {}, "body": None},
            "response_ok": {"ok": True, "status": "ok"},
        },
        {
            "method": "GET",
            "path": "/api/guide",
            "auth": None,
            "use": "This document — full API usage guide as JSON.",
            "request": {"query": {}, "body": None},
            "response_ok": {"ok": True, "guide": {"...": "..."}},
        },
        {
            "method": "GET",
            "path": "/api/skill-prompt",
            "auth": None,
            "use": "Returns a paste-ready prompt for teaching an LLM to use this memory API.",
            "request": {
                "query": {
                    "token_placeholder": "optional; default MEMORY_API_TOKEN env name",
                },
                "body": None,
            },
            "response_ok": {
                "ok": True,
                "prompt": "...markdown skill prompt...",
                "base_url": b,
            },
        },
        {
            "method": "GET",
            "path": "/api/memories",
            "auth": "memory:read",
            "use": (
                "List or search memories. Empty q = recent list; non-empty q = search. "
                "mode=hybrid (default) | semantic | keyword. Paginated. "
                "tag (repeatable, OR) and project are exact filters. "
                "Invalid type/scope/status/mode/tag/project → HTTP 400."
            ),
            "request": {
                "query": {
                    "q": "string (optional) search text",
                    "mode": "hybrid (default) | semantic | keyword",
                    "type": f"optional one of {MEMORY_TYPES}",
                    "scope": f"optional one of {MEMORY_SCOPES}",
                    "tag": "optional; repeatable; OR match on tags",
                    "project": "optional exact project name",
                    "status": "active (default) | archived | all",
                    "limit": "page size 1–200 (default 20)",
                    "page": "1-based page number (default 1)",
                    "skip": "optional absolute offset (overrides page)",
                },
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {
                "ok": True,
                "rows": [
                    {
                        "id": "hex",
                        "title": "...",
                        "type": "decision",
                        "tags": ["auth"],
                        "scope": "global",
                        "snippet": "preview…",
                        "created_at": "ISO-8601",
                        "updated_at": "ISO-8601",
                    }
                ],
                "count": 2,
                "total": 42,
                "page": 1,
                "page_size": 20,
                "total_pages": 3,
                "has_prev": False,
                "has_next": True,
            },
            "example": f'GET {b}/api/memories?q=auth&mode=semantic&tag=todo&project=memory&limit=10&page=1',
        },
        {
            "method": "POST",
            "path": "/api/memories/batch",
            "auth": "memory:read",
            "use": "Fetch up to 50 memories by id in one request. Missing/forbidden ids are listed in errors[].",
            "request": {
                "headers": {"Authorization": "Bearer <token>"},
                "body": {"ids": ["hex-id-1", "hex-id-2"]},
            },
            "response_ok": {
                "ok": True,
                "memories": [{"id": "hex", "content": "...", "version": 1}],
                "errors": [{"id": "missing", "error": "not found"}],
                "count": 1,
            },
            "example": f"POST {b}/api/memories/batch",
        },
        {
            "method": "POST",
            "path": "/api/memories",
            "auth": "memory:write",
            "use": "Store a new memory.",
            "request": {
                "headers": {
                    "Authorization": "Bearer <token>",
                    "Content-Type": "application/json",
                },
                "body": {
                    "content": "string, required — markdown body",
                    "title": "string, optional",
                    "type": f"optional, default note; one of {MEMORY_TYPES}",
                    "scope": f"optional, default global; one of {MEMORY_SCOPES}",
                    "tags": ["optional", "string array"],
                    "project": "optional",
                    "agent": "optional",
                    "metadata": "optional object; index-only key/value (not written into the markdown body)",
                },
            },
            "response_ok": {
                "ok": True,
                "memory": {
                    "id": "hex",
                    "title": "...",
                    "type": "decision",
                    "content": "...",
                    "tags": ["auth"],
                    "scope": "global",
                },
            },
            "example_body": {
                "title": "Use JWT for auth",
                "type": "decision",
                "tags": ["auth", "backend"],
                "scope": "global",
                "content": "Decided on JWT (RS256). Access 15m, refresh 30d.",
            },
        },
        {
            "method": "GET",
            "path": "/api/memories/{memory_id}",
            "auth": "memory:read",
            "use": "Fetch one memory including full content.",
            "request": {
                "path_params": {"memory_id": "memory id from list/search"},
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {
                "ok": True,
                "memory": {
                    "id": "hex",
                    "title": "...",
                    "type": "note",
                    "content": "full markdown body…",
                    "tags": [],
                    "scope": "global",
                },
            },
        },
        {
            "method": "PATCH",
            "path": "/api/memories/{memory_id}",
            "auth": "memory:write",
            "use": (
                "Update an existing memory. Only provided fields change; omit "
                "fields you do not want to modify. Optional If-Match (version "
                "or document ETag) / expected_version for compare-and-swap; mismatch "
                "is HTTP 412."
            ),
            "request": {
                "path_params": {"memory_id": "hex id"},
                "headers": {
                    "Authorization": "Bearer <token>",
                    "Content-Type": "application/json",
                    "If-Match": "optional version integer or ETag",
                },
                "body": {
                    "content": "optional markdown body",
                    "title": "optional",
                    "type": f"optional; one of {MEMORY_TYPES}",
                    "scope": f"optional; one of {MEMORY_SCOPES}",
                    "tags": ["optional", "string array (replaces tags when set)"],
                    "agent": "optional",
                    "project": "optional",
                    "expected_version": "optional int; compare-and-swap",
                    "metadata": "optional object; replaces metadata when set. Omit to leave it unchanged.",
                },
            },
            "response_ok": {
                "ok": True,
                "memory": {
                    "id": "hex",
                    "title": "...",
                    "type": "decision",
                    "content": "...",
                    "tags": ["auth"],
                    "scope": "global",
                },
            },
            "example_body": {
                "title": "Use JWT for auth (updated)",
                "content": "Access tokens 15m, refresh 30d. Rotation 90d.",
            },
        },
        {
            "method": "DELETE",
            "path": "/api/memories/{memory_id}",
            "auth": "memory:delete",
            "use": "Delete a memory permanently.",
            "request": {
                "path_params": {"memory_id": "hex id"},
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {"ok": True, "deleted": True, "id": "hex"},
        },
        {
            "method": "POST",
            "path": "/api/memories/{memory_id}/archive",
            "auth": "memory:write",
            "use": "Soft-delete: hide from default list/search; content is kept (recoverable).",
            "request": {
                "path_params": {"memory_id": "hex id"},
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {"ok": True, "memory": {"id": "hex", "archived_at": "2026-01-01T00:00:00+00:00"}},
        },
        {
            "method": "POST",
            "path": "/api/memories/{memory_id}/unarchive",
            "auth": "memory:write",
            "use": "Restore an archived memory to the active set.",
            "request": {
                "path_params": {"memory_id": "hex id"},
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {"ok": True, "memory": {"id": "hex", "archived_at": None}},
        },
        {
            "method": "POST",
            "path": "/api/memories/bulk-archive",
            "auth": "memory:write",
            "use": "Archive many memories by id.",
            "request": {
                "headers": {"Authorization": "Bearer <token>"},
                "body": {"ids": ["hex", "hex"]},
            },
            "response_ok": {"ok": True, "count": 2, "archived": ["hex"], "errors": []},
        },
        {
            "method": "POST",
            "path": "/api/memories/bulk-unarchive",
            "auth": "memory:write",
            "use": "Restore many archived memories by id.",
            "request": {
                "headers": {"Authorization": "Bearer <token>"},
                "body": {"ids": ["hex", "hex"]},
            },
            "response_ok": {"ok": True, "count": 2, "unarchived": ["hex"], "errors": []},
        },
        {
            "method": "POST",
            "path": "/api/memories/purge-archived",
            "auth": "memory:delete",
            "use": "Permanently delete archived memories (optional ?days=N to limit by age).",
            "request": {
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {"ok": True, "purged": 3},
        },
        {
            "method": "GET",
            "path": "/api/stats",
            "auth": "memory:read",
            "use": "Aggregate counts by type / scope / project.",
            "request": {
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {
                "ok": True,
                "stats": {
                    "total": 42,
                    "by_type": {"note": 10, "decision": 5},
                    "by_scope": {"global": 40},
                    "by_project": {},
                },
            },
        },
        {
            "method": "GET",
            "path": "/api/audit",
            "auth": "admin session cookie (never Bearer)",
            "use": (
                "Admin-only audit trail (last 30 days): logins + memory/token "
                "mutations per actor. Not available to API tokens."
            ),
            "request": {
                "query": {
                    "user": "exact actor name filter (optional)",
                    "action": "action filter, e.g. memory.store (optional)",
                    "days": "window in days, max 30 (default 30)",
                    "limit": "page size 1–200 (default 50)",
                    "page": "1-based page (default 1)",
                },
                "headers": {"Cookie": "memory_session=…"},
                "body": None,
            },
            "response_ok": {
                "ok": True,
                "rows": [
                    {
                        "id": "hex",
                        "ts": "ISO-8601",
                        "actor_kind": "admin | token | system",
                        "actor_name": "admin or token name",
                        "action": "memory.store",
                        "resource_type": "memory",
                        "resource_id": "hex",
                        "outcome": "success",
                        "ip": "1.2.3.4",
                        "details": {"type": "note"},
                    }
                ],
                "total": 1,
                "page": 1,
                "page_size": 50,
                "days": 30,
                "enabled": True,
            },
        },
        {
            "method": "GET",
            "path": "/api/audit/actors",
            "auth": "admin session cookie (never Bearer)",
            "use": "Per-user audit summary: actor names with event counts.",
            "request": {
                "query": {"days": "window in days, max 30 (default 30)"},
                "headers": {"Cookie": "memory_session=…"},
                "body": None,
            },
            "response_ok": {
                "ok": True,
                "actors": [
                    {"actor_name": "admin", "actor_kind": "admin", "count": 12, "last_ts": "ISO-8601"}
                ],
                "days": 30,
                "enabled": True,
            },
        },
    ]


def build_skill_prompt(
    base_url: str,
    *,
    token_env: str = "MEMORY_API_TOKEN",
    token_hint: Optional[str] = None,
) -> str:
    """Markdown skill (with YAML frontmatter) for always-on remote memory use."""
    base = (base_url or "").rstrip("/")
    token_line = (
        f"Use the API token from env `{token_env}` "
        f"(Bearer token issued in the memory admin UI → API Tokens)."
    )
    if token_hint:
        token_line = (
            f"Use Bearer token `{token_hint}` (or prefer env `{token_env}` if set)."
        )

    mcp_tools_table = "\n".join(
        f"| `{t['name']}` | {t['purpose']} | {t['when']} |"
        for t in MCP_TOOLS
    )

    return f"""---
name: remote-memory
description: >-
  ALWAYS-ON global memory at {base}. Use at session start, during work, and at
  end of every substantial task. Supports HTTP API (Bearer token) and local MCP
  tools (memory_store, memory_search, …). Recall preferences + relevant memory;
  store/update durable knowledge; sync this skill; run skills-sync when available.
  Triggers: remember, recall, save, decision, preference, setup, MCP, end of task.
---

# remote-memory — ALWAYS-ON skill

Use global memory on **every** session. Do **not** wait for the user to ask.
**Recall first** → work → **store/update** durable knowledge → **end-of-task checklist**.

## START HERE — pick your integration

| Mode | Best for | How you call it |
|------|----------|-----------------|
| **HTTP API** | Hosted server at `{base}` | `curl` / `fetch` with `Authorization: Bearer …` |
| **Local MCP** | Package on your machine + MCP-capable agent | Tool calls: `memory_store`, `memory_search`, … |

Both modes use the same memory service and data. You can use one or both.

### Path A — HTTP API (this hosted server)

1. Admin UI → **API Tokens** → Create token (`memory:read`, `memory:write`, `memory:delete` as needed).
2. Set environment:
   ```bash
   export MEMORY_API_BASE="{base}"
   export {token_env}="mem_tok_…"   # copy secret once — shown only at creation
   ```
3. Test:
   ```bash
   curl -sS -H "Authorization: Bearer ${{{token_env}}}" "{base}/api/memories?limit=3"
   ```
   Expect `{{"ok":true,"rows":[...],...}}`. The list key is **`rows`** (not `memories` / `results`).
4. Install this skill file into your agent's skills dir (see **Install skill** below).

### Path B — Local MCP server (Cursor, Claude Code, Codex, …)

1. Install the package (from the memory repo):
   ```bash
   cd <memory-repo>/server && pip install -e .
   ```
2. Configure MongoDB Atlas + Cloudflare R2:
   ```bash
   memory setup          # interactive wizard; tests both connections
   memory setup --check  # verify later
   ```
   Credentials save to `~/.config/memory/creds.db` — **do not** put secrets in `mcp.json`.
3. Register MCP with every detected tool:
   ```bash
   memory mcp install       # writes server entry for Cursor, Claude, Codex, …
   memory mcp status        # Registered ✓ per tool
   memory mcp install --dry-run   # preview only
   ```
4. Verify in your agent: call **`memory_stats()`** — should return counts without error.

#### MCP config snippets (if manual install needed)

**Cursor** — `~/.cursor/mcp.json`:
```json
{{
  "mcpServers": {{
    "memory": {{
      "command": "python",
      "args": ["-m", "memory_mcp.server"]
    }}
  }}
}}
```

**Claude Code:**
```bash
claude mcp add memory -- python -m memory_mcp.server
claude mcp list
```

**Codex / Copilot CLI:**
```bash
codex mcp add memory -- python -m memory_mcp.server
```

**Generic stdio MCP client** — server name should be `memory` so tools appear as `memory_store`, `memory_search`, etc.

### MCP tools reference

| Tool | Purpose | When to use |
|------|---------|-------------|
{mcp_tools_table}

**MCP workflow:** `memory_search(query="…", mode="hybrid")` → read previews → `memory_get(id)` only for the best match → `memory_update` if exists else `memory_store`.

`memory_store` / `memory_update` also accept an optional `metadata` object (index-only; returned by search/get). HTTP-only extras with no MCP tool yet: compare-and-swap update (`If-Match` / `expected_version`, HTTP 412 on stale) and batch get (`POST /api/memories/batch`) — use the HTTP path in **HTTP API operations** below for those.

**Search modes** (default `hybrid`):
- HTTP: `GET /api/memories?q=…&mode=hybrid|semantic|keyword`
- CLI: `memory search "…" --mode semantic`
- MCP: `memory_search(query="…", mode="semantic")`
- `hybrid` = keyword `$text` + vector meaning (RRF). `semantic` = meaning only. `keyword` = full-text only. Semantic/hybrid fall back to keyword if embeddings are off.

## Configuration (HTTP)

- **Base URL:** `{base}` (env `MEMORY_API_BASE`)
- **Auth:** `Authorization: Bearer <token>`
- {token_line}
- **Token file (optional):** `~/.grok/skills/remote-memory/.env` — source when env unset:
  `set -a && source "$HOME/.grok/skills/remote-memory/.env" && set +a`
- **JSON guide:** `{base}/api/guide` (includes MCP + HTTP setup)
- **OpenAPI:** `{base}/openapi.json` · **Swagger:** `{base}/docs`
- **This prompt:** `{base}/api/skill-prompt` · **Skill pack:** `{base}/api/skill-pack.zip`

**Response envelope:** success `{{"ok": true, ...}}` · error `{{"ok": false, "error": "..."}}`.
**HTTP 401** → token missing/expired (create in API Tokens). **403** → need broader scopes.

## ALWAYS-ON workflow (every session)

1. **Recall at start** (do not wait to be asked):
   - HTTP: `GET /api/memories?type=preference&limit=20` and `GET /api/memories?q=<topic>&mode=hybrid&limit=20`
   - MCP: `memory_search(query="", type="preference")` and `memory_search(query="<topic>", mode="hybrid")`
   - Natural-language recall: add `mode=semantic` / `--mode semantic`.
2. Show top **snippets**; fetch full body only when needed (`GET /api/memories/{{id}}` or `memory_get`).
3. **During work** — store or update durable facts, decisions, preferences, tasks **same turn**.
4. **Search before store** — if a match exists, `PATCH` / `memory_update`; else `POST` / `memory_store`.
5. **Never** store secrets, passwords, API tokens, or private keys.

## End-of-task checklist (required)

After every substantial task (feature, fix, review, setup, design decision):

1. **Update memory** — search first; `PATCH`/`memory_update` or `POST`/`memory_store` (`decision` / `fact` / `preference` preferred). One memory = one idea.
2. **Sync remote-memory skill** to local tool dirs:
   - From memory repo: `./scripts/sync-remote-skill.sh`
   - Or: `curl -fsS "{base}/api/skill-prompt?format=text" > ~/.cursor/skills/remote-memory/SKILL.md` (adjust path per tool).
3. **skills-sync** — if installed, run at end of task after skill changes. If missing, search memory for `skills-sync` — do not skip silently.

## When to store / update

| Event | type | scope |
|-------|------|--------|
| User preference or standing rule | `preference` | `global` |
| Architecture / product choice + why | `decision` | global or project |
| Verified fact / env setup | `fact` | global or project |
| Open work item | `task` | project |
| PR review ledger / doc | `note` or `reference` | project |
| Reusable snippet | `code` | project |

Default scope **`global`** unless clearly project-specific. **Do not** store ephemeral scratch or secrets.

## HTTP API operations

### 1. Search / list (`memory:read`)

```http
GET {base}/api/memories?q={{query}}&mode=hybrid&type={{optional}}&scope={{optional}}&tag={{optional}}&project={{optional}}&limit=20&page=1
Authorization: Bearer ${{{token_env}}}
```

- `mode`: `hybrid` (default) | `semantic` | `keyword`. Use `semantic` for meaning, `keyword` for exact terms.
- `tag` (repeatable, OR) and `project` (exact) filter the index. Invalid type/scope/status/mode/empty tag or project → HTTP 400.
- Omit `q` → newest first. Pagination: `page` (1-based), `limit` (1–200).
- Response: `rows[]` (id, title, type, tags, scope, snippet, timestamps), `total`, `page`, `page_size`, `total_pages`.

### 2. Get full memory (`memory:read`)

```http
GET {base}/api/memories/{{id}}
Authorization: Bearer ${{{token_env}}}
```

Returns `memory` with full `content` (markdown) and `version`.

### 2b. Batch get (`memory:read`)

```http
POST {base}/api/memories/batch
Authorization: Bearer ${{{token_env}}}
Content-Type: application/json

{{ "ids": ["id-1", "id-2"] }}
```

Up to 50 ids. Response: `memories[]` plus `errors[]` for missing or forbidden ids.

### 3. Store (`memory:write`)

```http
POST {base}/api/memories
Authorization: Bearer ${{{token_env}}}
Content-Type: application/json

{{
  "content": "required markdown body",
  "title": "optional",
  "type": "note|fact|decision|task|preference|reference|code|conversation",
  "scope": "global|project|agent|user",
  "tags": ["optional"],
  "project": "optional",
  "metadata": {{"source": "optional object, index-only"}}
}}
```

`metadata` is stored on the search index and returned by GET. It is not copied into the memory's markdown body. PATCH replaces the whole metadata object when the field is present; omit it to leave metadata unchanged.

### 4. Update (`memory:write`)

```http
PATCH {base}/api/memories/{{id}}
Authorization: Bearer ${{{token_env}}}
Content-Type: application/json
If-Match: 1

{{ "title": "optional", "content": "optional", "tags": ["replaces full list when set"], "metadata": {{"k": "v"}}, "expected_version": 1 }}
```

Only send fields that change. Prefer `PATCH` over duplicate `POST`. `If-Match` may be a version integer or the document's ETag; stale values return HTTP 412. Omit the precondition for last-write-wins.

A token may also be limited to projects, tags, or memory scopes (`global|project|agent|user`). Empty allowlists add no extra limit and combine with own/all. A query, read, store, or update outside that allowlist is HTTP 403.

### 5. Delete (`memory:delete`)

```http
DELETE {base}/api/memories/{{id}}
Authorization: Bearer ${{{token_env}}}
```

### 6. Stats (`memory:read`)

```http
GET {base}/api/stats
Authorization: Bearer ${{{token_env}}}
```

## Install / refresh this skill

```bash
# preferred — from memory repo
./scripts/sync-remote-skill.sh

# or fetch live prompt
curl -fsS "{base}/api/skill-prompt?format=text" \\
  > ~/.cursor/skills/remote-memory/SKILL.md   # Claude: ~/.claude/skills/…, etc.

# or download skill pack (SKILL.md + .env.example)
curl -fsS -o skill-pack.zip "{base}/api/skill-pack.zip"
```

## Quick curl checks (HTTP)

```bash
set -a && source "$HOME/.grok/skills/remote-memory/.env" 2>/dev/null; set +a

curl -sS -H "Authorization: Bearer ${{{token_env}}}" \\
  "{base}/api/memories?q=test&mode=semantic&limit=5"

curl -sS -X POST -H "Authorization: Bearer ${{{token_env}}}" \\
  -H "Content-Type: application/json" \\
  -d '{{"content":"Hello remote memory","type":"note","tags":["test"]}}' \\
  "{base}/api/memories"

curl -sS -X PATCH -H "Authorization: Bearer ${{{token_env}}}" \\
  -H "Content-Type: application/json" \\
  -d '{{"title":"Hello remote memory (updated)"}}' \\
  "{base}/api/memories/<id>"
```
"""
