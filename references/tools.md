# MCP tool catalog

The `memory-mcp` server exposes eight tools. Each returns a JSON string.
Argument types: `str`, `Optional[str]`, `List[str]`, `Dict[str, Any]`, `int`,
`bool`. Datetimes in output are ISO-8601 UTC.

## memory_store

Create a memory: write `.md` to R2, then index in Mongo.

| Arg | Type | Required | Notes |
|---|---|---|---|
| `content` | str | yes | markdown body |
| `title` | str? | no | defaults to first line of `content` (≤80 chars) |
| `type` | str | no | `note` (default); see Enums below |
| `tags` | [str]? | no | freeform |
| `scope` | str? | no | `global` (default) |
| `project` | str? | no | auto-detected from cwd by some clients |
| `agent` | str? | no | tool name writing the memory |
| `source` | str? | no | URL / file path |
| `metadata` | dict? | no | freeform extras |

Returns the created memory (public view, includes `id`, `r2_key`, timestamps).

**Example**
```jsonc
memory_store(
  content="Decided on JWT (RS256). Access 15m, refresh 30d.",
  title="Use JWT for stateless auth",
  type="decision",
  tags=["auth","backend"],
  scope="project",
  project="myapp",
  agent="claude"
)
```

## memory_search

Search with optional filters. Returns previews (no `content`).

| Arg | Type | Default | Notes |
|---|---|---|---|
| `query` | str | — | empty string = match-all (recent) |
| `mode` | str | `hybrid` | `keyword` (full-text `$text`), `semantic` (vector meaning), `hybrid` (both, RRF) |
| `tags` | [str]? | — | match memories with **any** of these tags |
| `scope` | str? | — | |
| `project` | str? | — | |
| `type` | str? | — | |
| `limit` | int | 20 | 1–200 |

CLI: `memory search "auth strategy" --mode semantic`.
MCP: `memory_search(query="auth strategy", mode="semantic")`.
HTTP: `GET /api/memories?q=auth+strategy&mode=semantic`.

`semantic`/`hybrid` fall back to keyword if embeddings are off. Empty `query` is newest-first (mode unused).
Each result adds `snippet` (flattened, ≤160 chars) and `score` (when scored).

## memory_get

| Arg | Type | Default | Notes |
|---|---|---|---|
| `memory_id` | str | — | required |
| `include_content` | bool | true | if false, metadata only (no R2 fetch) |

Returns the memory; `content` is the full markdown body fetched from R2.

## memory_download

| Arg | Type | Default | Notes |
|---|---|---|---|
| `memory_id` | str | — | required |
| `url` | bool | false | if true, return presigned URL instead of body |

Returns `{"id","r2_key","markdown"}` (or `{"url", "public_url"?}` when `url=true`).

## memory_update

Update an existing memory. Rewrites R2 `.md` + updates Mongo. Omitted fields
keep their current value.

| Arg | Type | Notes |
|---|---|---|
| `memory_id` | str | required |
| `content`/`title`/`type`/`tags`/`scope`/`project`/`agent`/`source`/`metadata` | … | all optional; only provided ones change |

Returns the updated memory.

## memory_delete

| Arg | Type | Notes |
|---|---|---|
| `memory_id` | str | required |

Removes the Mongo index first, then the R2 `.md`. Returns
`{"id","deleted":true}`.

## memory_list

Filtered browsing, no full-text. Newest first.

| Arg | Type | Default |
|---|---|---|
| `tags`/`scope`/`project`/`type` | … | optional filters |
| `limit` | int | 50 (1–500) |

Returns previews (no `content`).

## memory_stats

No args. Returns counts:

```jsonc
{
  "total": 42,
  "by_type": {"note": 20, "decision": 12, ...},
  "by_scope": {"global": 30, "project": 12},
  "by_project": {"myapp": 10, "null": 32},
  "collection": "memories",
  "database": "llm_memory"
}
```

## Enums

- **type**: `note`, `fact`, `decision`, `task`, `preference`, `reference`,
  `code`, `conversation`. Invalid values fall back to `note`.
- **scope**: `global`, `project`, `agent`, `user`. Invalid values fall back to
  `global`.

## Errors

- Config missing → server startup fails with a clear message listing the
  missing env vars / config keys.
- `NotFound` (get/update/delete on a missing id) → returned as an error result.
- R2 unreachable during a write → the operation fails; Mongo index is not
  created (no orphan).
