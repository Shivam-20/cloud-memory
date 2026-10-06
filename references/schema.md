# Schema & index reference

## v1 Mongo index document

Collection: `memories` (configurable via `MEMORY_COLLECTION`) in database
`llm_memory` (via `MONGODB_DB`).

```python
{
  "_id": str,               # uuid4 hex; also the memory id
  "r2_key": str,            # "memories/{_id}.md" — pointer to R2 object
  "content": str,           # searchable body (powers $text); mirrors R2 body
  "title": str | None,
  "type": str,              # note|fact|decision|task|preference|reference|code|conversation
  "tags": [str],
  "scope": str,             # global|project|agent|user
  "project": str | None,
  "agent": str | None,      # which tool wrote it
  "source": str | None,     # url / file / conversation ref
  "owner": str | None,      # token id that created it; null on pre-ownership docs
  "metadata": dict,         # freeform extras
  "r2_etag": str | None,    # R2 object ETag (change detection)
  "bytes": int | None,      # .md object size
  "archived_at": datetime | None,  # index-only; null = active. Never written to R2
  "embedding": list | None, # RESERVED: 768-dim Workers AI vector (always None until Phase 2)
  "created_at": datetime,
  "updated_at": datetime,
  "expires_at": datetime | None,
}
```

## v1 indexes

Created idempotently by `ensure_indexes()` on first use (and by `memory setup`).

| Name | Spec | Purpose |
|---|---|---|
| `text_content_tags` | `text(content, tags, title)` weights `{content:3, tags:2, title:2}` | full-text search |
| `scope_project_type` | `(scope, project, type)` | common filter combo |
| `tags` | `tags` | tag filter |
| `r2_key_unique` | `r2_key` unique | one index doc per R2 object |
| `expires_ttl` | `expires_at`, `expireAfterSeconds: 0` | auto-delete expired docs |

> Mongo TTL only removes the index doc; an expired memory's `.md` stays in R2
> until `delete` is called. v2 may add a sweep.

## v1 R2 object

`memories/{id}.md` — `Content-Type: text/markdown; charset=utf-8`. Body:

```markdown
---
id: <id>
type: decision
tags: [auth, backend]
scope: project
project: myapp
agent: claude
source: https://...
owner: tok_…
created_at: 2026-08-04T12:00:00+00:00
updated_at: 2026-08-04T12:05:00+00:00
expires_at: null
---
# <title>

<full markdown body>
```

Frontmatter is generated/parsed by `memory_mcp/schema.py` (minimal hand-rolled
YAML — flat scalars + string lists only; no PyYAML dependency).

## Enums

- **type**: `note`, `fact`, `decision`, `task`, `preference`, `reference`,
  `code`, `conversation`.
- **scope**: `global`, `project`, `agent`, `user`.

Invalid values raise `StoreError`.

`archived_at` is **index-only**: it lives on the Mongo doc and is omitted from
`FRONTMATTER_KEYS`, so archive/unarchive never rewrite the R2 `.md`.

## Phase 2 embeddings (locked, not yet built)

The `embedding` field is already `None` on v1 docs, so filling it later needs
no schema migration. Locked design (see
[`semantic-search-plan.md`](semantic-search-plan.md) and
[`roadmap.md`](roadmap.md)):

1. **Embeddings on store/update.** Cloudflare Workers AI
   `@cf/baai/bge-base-en-v1.5` (**768-dim**). Best-effort: a provider error
   leaves `embedding=None` and the write still succeeds.
2. **Vector store.** The existing Mongo `embedding` field. In-app cosine
   ranking on M0 Atlas at current scale.
3. **Hybrid `memory_search`.** Embed the query, merge with `$text` (weighted /
   RRF). Regex stays last-resort. Filters (`tags`/`scope`/…) apply to both.
4. **Backfill.** `memory embed-backfill` for docs stored before embeddings
   were enabled.

Scaling path at ~50k+ memories: Cloudflare Vectorize or Atlas Vector Search.
Do not mix embedding models in one index.
