# RD: P0 merge write-scope (unknown-route fail-closed)

## Goal

A Bearer token with only `memory:read` must not be able to archive memories
via `POST /api/memories/merge`. Mutating memory routes require an explicit
write (or delete) scope. Unmatched mutating `/api/memories*` methods fail
closed with HTTP 400 instead of falling through to `memory:read`.

## Scope

- In:
  - `POST /api/memories/merge` requires `memory:write`.
  - Unmatched POST/PUT/PATCH/DELETE under `/api/memories` return HTTP 400
    (`{"ok": false, "error": "Unknown API route"}`) — no read fallthrough.
  - Archive / unarchive / bulk-edit / restore / link already require write;
    keep that mapping.
- Out:
  - Tag/project HTTP list filters (roadmap item 2).
  - Batch read, ETag/If-Match (three API improvements).
  - Turning on production rate limits.
  - Changing GET `/api/memories*` (still `memory:read`).
  - Changing the `/api` admin-cookie default for users/webhooks/export/import.
  - Deploy to OCI.

## Acceptance criteria

- [x] AC1: `required_scope("POST", "/api/memories/merge") == "memory:write"`.
- [x] AC2: A `memory:read` token posting merge gets HTTP 403 with
      `missing scope memory:write`; the merge-id memory stays active.
- [x] AC3: A `memory:read`+`memory:write` token can still merge (archives the
      extras).
- [x] AC4: `required_scope("POST", "/api/memories/not-a-route")` is the
      unknown-route sentinel; HTTP POST of that path is 400, not 200/403-as-read.
- [x] AC5: Existing mapped routes keep their scopes (GET list = read,
      POST archive = write, POST purge-archived = delete).

## Constraints & invariants

- Fail closed: mutating methods never default to `memory:read`.
- Response envelope stays `{"ok": false, "error": "..."}`.
- Open mode (no `MEMORY_ADMIN_PASSWORD`) still skips scope checks after the
  unknown-route gate, matching localhost-only bind policy.
- Do not stage or commit unless asked.

## References (researched)

- Bug: `server/memory_mcp/web/auth.py` `required_scope` — after GET/write/delete
  suffix checks, unmatched `/api/memories*` POSTs `return "memory:read"`
  (the merge path is not in the write suffix list).
- Merge handler: `app.py` `POST /api/memories/merge` → `store.merge()` archives
  `merge_ids` (Mongo-only archive, R2 kept).
- Authorize: `authorize_request` maps missing scope → 403
  `Forbidden: missing scope {scope}`; middleware returns that status via
  `JSONResponse`.
- Existing write mapping tests: `server/tests/test_api_tokens.py`
  `test_required_scope_archive_routes`.
- Merge behavior test (open mode): `test_duplicates_and_merge_api` in
  `test_web_api.py`.
- Cloud contract: note `5c88612c6cdf43e8bc6ad18c0c335cab` (V1 roadmap P0)
  and analysis `c874ac3dd7e34daaacd6e6f634c95609`.

## Open questions

None blocking. Unknown-route 400 applies to unmatched *mutating* memories
paths; GET remains read so `GET /api/memories/{id}` stays valid.
