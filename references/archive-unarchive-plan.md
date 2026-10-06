# Archive / Unarchive / Delete — Feature Plan

**Status: shipped.** Archive/unarchive are Mongo-only `$set`s on
`archived_at`; R2 is never rewritten. CLI: `memory archive|unarchive|purge`.
API: `POST /api/memories/{id}/archive`, `/unarchive`, bulk + purge.

## Goal

Give every memory one of three lifecycle states:

- **Active** (default): appears in `list`, `search`, `count`, and `stats`.
- **Archived** (soft-delete): hidden from normal views, but the Mongo index doc
  and the R2 `.md` object are kept, so it is fully recoverable.
- **Deleted** (hard-delete): current behavior — Mongo index doc and R2 object
  are permanently removed.

Archive/unarchive are cheap `$set` operations on a single field; no R2 writes.

## Data model

Add one nullable field to the memory shape:

- `archived_at: datetime | null` — `null` (or absent) means active; a
  timestamp means archived.

This is the single source of truth. Do **not** add a separate boolean — the
presence/absence of the timestamp is unambiguous.

Touchpoints:

- `schema.build_index_doc(...)` — include `archived_at: None` for new memories.
- `schema.public_view(...)` — already passes through unknown keys and ISO-dates
  datetimes, so `archived_at` is exposed automatically once stored.
- Index-only field: `archived_at` is **not** added to `FRONTMATTER_KEYS`. Archive
  and unarchive are Mongo-only `$set` operations that never rewrite the R2 `.md`,
  so putting it in the frontmatter would leave stale values in R2. It lives in
  the Mongo index doc alongside `r2_etag` / `bytes`.

Keep `expires_at` (TTL) unrelated to archive. They are different concerns and
must not be conflated.

## Store layer (`server/memory_mcp/store.py`)

New methods:

- `archive(memory_id) -> dict` — `$set: {archived_at: _now()}`; return the
  updated `public_view`.
- `unarchive(memory_id) -> dict` — `$set: {archived_at: None}`; return the
  updated `public_view`.
- `purge_archived(before: datetime | None = None) -> int` — hard-delete every
  archived memory (optionally only those archived before `before`); return the
  count deleted. Deletes the R2 object for each, mirroring `delete()`.

Filtering changes:

- `_build_filter(...)` adds `archived_at: None` by default so `list`, `search`,
  `count`, and `stats` exclude archived memories.
- Add an `include_archived: bool = False` (or `archived: bool | None`) argument
  to `list` / `search` / `count` so callers can opt in to seeing archived items.
- `get` and `download` keep working on archived items (needed to preview/restore).

`delete()` is unchanged — it remains the hard delete.

## API layer (`server/memory_mcp/web/app.py`)

New endpoints (mirror the existing memories routes):

- `POST /api/memories/{memory_id}/archive` — archive one.
- `POST /api/memories/{memory_id}/unarchive` — restore one.
- `GET /api/memories?status=active|archived|all` — filter the list by lifecycle
  state (default `active`).
- `POST /api/memories/bulk-archive` — archive many ids (mirror `bulk-delete`).
- `POST /api/memories/bulk-unarchive` — restore many ids.
- `POST /api/memories/purge-archived` — optional; hard-delete archived items
  older than N days (body: `{ older_than_days: int }`).

Audit + webhooks (follow the existing `_record_audit` / `_fire_webhook` pattern):

- `memory.archive`, `memory.unarchive`, `memory.bulk_archive`,
  `memory.bulk_unarchive`, `memory.purge_archived`.

Scopes: archive/unarchive require `memory:write` (same as update); purge
requires `memory:delete`.

## CLI (`server/memory_mcp/cli.py`)

- `memory archive <id>` and `memory unarchive <id>`.
- `memory list --archived` to list archived memories.
- `memory purge --older-than <days>` (optional).

## Web UI (`server/memory_mcp/web/static/`)

- Archive / Restore actions on each memory card.
- A "trash / archived" filter toggle in the memories tab.
- A "Restore" button in the archived view.

## Out of scope (not required)

- Auto-archive on TTL — `expires_at` already covers time-based expiry.
- Recycle-bin retention window / scheduled auto-purge — defer.
- Per-user or per-scope archive policies — global archive is sufficient for now.

## Implementation order + tests

1. **Schema** — `archived_at` in `build_index_doc`, `FRONTMATTER_KEYS`,
   `public_view`; update `tests/test_store.py` for frontmatter round-trip.
2. **Store** — `archive` / `unarchive` / `purge_archived` + filter-by-default;
   add mongomock unit tests.
3. **API** — endpoints + audit/webhooks; add `tests/test_web_api.py` cases.
4. **CLI** — archive/unarchive/list --archived commands.
5. **Web UI** — card actions + filter toggle + restore view.
