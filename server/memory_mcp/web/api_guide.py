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
        ],
    },
    {
        "scope": "memory:delete",
        "allows": [
            "DELETE /api/memories/{id}",
            "POST /api/memories/bulk-delete",
        ],
    },
]


def build_api_guide(base_url: str) -> Dict[str, Any]:
    """Structured API reference for humans and LLM tools."""
    base = (base_url or "").rstrip("/")
    return {
        "name": "memory HTTP API",
        "version": "1",
        "base_url": base,
        "description": (
            "Global searchable memory for LLMs. Content lives in Cloudflare R2 "
            "(.md files); MongoDB Atlas provides full-text search. Clients "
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
                "403": "Valid token but missing required scope, or admin-only route",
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
        "openapi": f"{base}/openapi.json",
        "swagger_ui": f"{base}/docs",
        "redoc": f"{base}/redoc",
        "endpoints": _endpoints(base),
        "quickstart": {
            "env": {
                "MEMORY_API_BASE": base,
                "MEMORY_API_TOKEN": "mem_tok_… (from API Tokens tab)",
            },
            "search": (
                f'curl -sS -H "Authorization: Bearer $MEMORY_API_TOKEN" '
                f'"{base}/api/memories?q=authentication&limit=10&page=1"'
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
                "List or full-text search memories. Empty q = recent list; "
                "non-empty q = search. Paginated."
            ),
            "request": {
                "query": {
                    "q": "string (optional) search text",
                    "type": f"optional one of {MEMORY_TYPES}",
                    "scope": f"optional one of {MEMORY_SCOPES}",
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
            "example": f'GET {b}/api/memories?q=auth&limit=10&page=1',
        },
        {
            "method": "POST",
            "path": "/api/memories",
            "auth": "memory:write",
            "use": "Store a new memory (writes R2 .md + Mongo index).",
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
            "use": "Fetch one memory including full content from R2.",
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
                "fields you do not want to modify."
            ),
            "request": {
                "path_params": {"memory_id": "hex id"},
                "headers": {
                    "Authorization": "Bearer <token>",
                    "Content-Type": "application/json",
                },
                "body": {
                    "content": "optional markdown body",
                    "title": "optional",
                    "type": f"optional; one of {MEMORY_TYPES}",
                    "scope": f"optional; one of {MEMORY_SCOPES}",
                    "tags": ["optional", "string array (replaces tags when set)"],
                    "agent": "optional",
                    "project": "optional",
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
            "use": "Delete memory from Mongo + R2.",
            "request": {
                "path_params": {"memory_id": "hex id"},
                "headers": {"Authorization": "Bearer <token>"},
                "body": None,
            },
            "response_ok": {"ok": True, "deleted": True, "id": "hex"},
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

    return f"""---
name: remote-memory
description: >-
  ALWAYS-ON global remote memory at {base}. Use at session start, during work,
  and at end of every substantial task. Recall preferences + relevant memory;
  store/update durable knowledge; sync this skill to local tools; run skills-sync
  when available. Triggers: any task, remember, recall, save, decision,
  preference, review, setup, end of task, skills sync.
---

# Skill: remote-memory (HTTP) — ALWAYS-ON

Global remote memory for **every** session. Do **not** wait for the user to ask.
Recall first, store or update durable knowledge during work, then run the
**end-of-task checklist** after every substantial task.

## Configuration

- **Base URL:** `{base}` (env `MEMORY_API_BASE`)
- **Auth:** `Authorization: Bearer <token>`
- {token_line}
- **Token file (optional):** `~/.grok/skills/remote-memory/.env` or the same
  path under your tool's skills dir — source when env is unset:
  `set -a && source "$HOME/.grok/skills/remote-memory/.env" && set +a`
- **OpenAPI:** `{base}/openapi.json`
- **Swagger UI:** `{base}/docs`
- **JSON guide:** `{base}/api/guide`
- **This skill prompt:** `{base}/api/skill-prompt`

All successful JSON responses use `{{"ok": true, ...}}`. Errors use `{{"ok": false, "error": "..."}}`.

## Always-on workflow

1. **Recall at session / task start** — without being asked:
   - `GET /api/memories?type=preference&limit=20`
   - `GET /api/memories?q={{relevant topic}}&limit=20`
2. Show top snippets; only `GET /api/memories/{{id}}` when full body is needed.
3. **During work** — when a durable fact, decision, preference, task, or
   reference appears, **store or update the same turn** (do not wait to be asked).
4. **Update, don't duplicate** — search first; if a match exists, `PATCH`; else `POST`.
5. **End of every substantial task** — complete the checklist below before claiming done.
6. **Never** store secrets, passwords, API tokens, or private keys.
7. On HTTP 401: token missing/expired — tell the user to create a token in admin UI → API Tokens.
8. On HTTP 403: need broader token scopes (`memory:read` / `memory:write` / `memory:delete`).

## End-of-task checklist (required)

After every substantial task (feature, fix, review, setup, design decision):

1. **Update remote memory** — search for an existing memory; `PATCH` it or `POST` a new one
   (`decision` / `fact` / `preference` preferred). One memory = one clear idea.
2. **Sync remote-memory skill** to local LLM tool dirs so agents keep this always-on prompt:
   - Prefer (from the memory repo): `./scripts/sync-remote-skill.sh`
   - Else fetch `{base}/api/skill-prompt?format=text` into each tool's
     `skills/remote-memory/SKILL.md` (Claude, Grok, Codex, Cursor, …).
3. **skills-sync** — if the `skills-sync` skill is installed, run it at end of task
   (especially after creating or editing any skill). If missing and skills changed,
   search memory for `skill: skills-sync` / install it — do not skip silently.

## When to store / update (proactive)

| Event | type | scope |
|-------|------|--------|
| User preference or standing rule | `preference` | `global` |
| Architecture / product choice + why | `decision` | global or project |
| Verified fact / env setup | `fact` | global or project |
| Open work item | `task` | project |
| PR review ledger / doc | `note` or `reference` | project |
| Reusable snippet | `code` | project |

Default scope **`global`** unless clearly project-specific.

## When NOT to store

- Ephemeral scratch for a single turn
- Secrets, tokens, passwords, private keys

## API operations

### 1. Search / list memories (`memory:read`)

```http
GET {base}/api/memories?q={{query}}&type={{optional}}&scope={{optional}}&limit=20&page=1
Authorization: Bearer ${{{token_env}}}
```

- Omit `q` to list newest first.
- Pagination: `page` (1-based) + `limit` (1–200).
- Response fields: `rows[]` (id, title, type, tags, scope, snippet, timestamps), `total`, `page`, `page_size`, `total_pages`.

### 2. Get full memory (`memory:read`)

```http
GET {base}/api/memories/{{id}}
Authorization: Bearer ${{{token_env}}}
```

Returns `memory` including full `content` (markdown).

### 3. Store memory (`memory:write`)

```http
POST {base}/api/memories
Authorization: Bearer ${{{token_env}}}
Content-Type: application/json

{{
  "content": "required markdown body",
  "title": "optional",
  "type": "note|fact|decision|task|preference|reference|code|conversation",
  "scope": "global|project|agent|user",
  "tags": ["optional", "tags"]
}}
```

Rules:
- One memory = one clear idea (split compound notes).
- Prefer `type=decision` for choices + rationale; `fact` for verified info; `preference` for durable prefs.
- Default scope `global` unless project-specific.

### 4. Update memory (`memory:write`)

```http
PATCH {base}/api/memories/{{id}}
Authorization: Bearer ${{{token_env}}}
Content-Type: application/json

{{
  "content": "optional — new markdown body",
  "title": "optional",
  "type": "optional",
  "scope": "optional",
  "tags": ["optional — replaces full tag list when provided"],
  "agent": "optional",
  "project": "optional"
}}
```

Rules:
- Only send fields that should change; omitted fields stay as-is.
- Prefer `PATCH` over creating duplicates when correcting or expanding an existing memory.
- Return the updated `id` and a short confirmation of what changed.

### 5. Delete memory (`memory:delete`)

```http
DELETE {base}/api/memories/{{id}}
Authorization: Bearer ${{{token_env}}}
```

### 6. Stats (`memory:read`)

```http
GET {base}/api/stats
Authorization: Bearer ${{{token_env}}}
```

## Install / refresh local skill

This document **is** the skill. Install or refresh with:

```bash
# from the memory repo (preferred)
./scripts/sync-remote-skill.sh

# or fetch the live prompt
curl -fsS "{base}/api/skill-prompt?format=text" \\
  > ~/.grok/skills/remote-memory/SKILL.md   # adjust path per tool
```

Set env:

```bash
export MEMORY_API_BASE="{base}"
export {token_env}="mem_tok_…"   # from admin UI → API Tokens (copy once)
```

## Quick curl checks

```bash
set -a && source "$HOME/.grok/skills/remote-memory/.env" 2>/dev/null; set +a

curl -sS -H "Authorization: Bearer ${{{token_env}}}" \\
  "{base}/api/memories?q=test&limit=5"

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
