# RD: HTTP tag/project filters, batch read, conditional update

## Goal

HTTP clients can filter list/search by tag and project (same as MCP), get an
explicit error for invalid filters, fetch many memories in one round-trip, and
opt into compare-and-swap updates via `If-Match` / `expected_version`.

## Scope

- In:
  - `GET /api/memories` query params `tag` (repeatable, OR) and `project`.
  - HTTP 400 for invalid `tag`/`project`/`type`/`scope`/`status`/`mode`
    (no silent coerce, no silent ignore of tag/project).
  - `POST /api/memories/batch` body `{ids: [...]}` — `memory:read`, max 50.
  - Mongo `version` (int, start 1); PATCH `If-Match` and body `expected_version`;
    mismatch → HTTP 412. Absent precondition keeps last-write-wins.
- Out:
  - Deploy to OCI.
  - SSO / scoped tokens / Slack / Prometheus scrape.
  - Changing GET unmatched `/api/memories*` (still read).
  - Requiring If-Match on every PATCH.

## Acceptance criteria

- [x] AC1: `GET /api/memories?tag=todo&type=task` returns only rows with tag
      `todo` and type `task`.
- [x] AC2: `GET /api/memories?project=memory` returns only that project;
      combined `tag` + `q` still filters.
- [x] AC3: Invalid `type`/`status`/`mode`, or empty `tag`/`project`, is HTTP 400
      `{"ok": false, "error": "..."}` — not an unfiltered 200 and not a silent empty
      from ignored params.
- [x] AC4: `?status=active|archived|all` and `?mode=keyword|semantic|hybrid` still
      behave as before when valid.
- [x] AC5: OpenAPI `GET /api/memories` lists `tag` and `project`.
- [x] AC6: `POST /api/memories/batch` with two ids returns both; missing id is in
      `errors`; requires `memory:read` (not write).
- [x] AC7: New memories expose `version` 1; PATCH without If-Match increments it;
      PATCH with stale `If-Match` / `expected_version` is 412 and does not write.

## Constraints & invariants

- Store `_build_filter` already supports `tags` (`$in` OR) and `project` equality.
  HTTP must forward them; no new Mongo index.
- Owner filter for own-tokens still applies to list/search/get/batch/update.
- Envelope stays `{ok, ...}`. Use HTTP 400/412 (not 200) for these new errors.
- Unmatched mutating memories routes stay 400 unknown (P0). Batch is an explicit
  `memory:read` POST exception.

## References

- Store: `store.py` `list`/`search`/`count`/`_build_filter` already take `tags`,
  `project`. `update` is read → R2 put → `find_one_and_update({"_id"})` with no
  version (lines ~674–788).
- HTTP gap: `app.py` `list_memories` (~1283) has no `tag`/`project`; silently
  coerced `status`/`mode`.
- Cloud notes: task `a3d6f81e048a430e9f57fd3ba4224e2c`, plan `32636c0b424443b6bab7788c196b17f7`,
  three improvements `541c6f3eff374a11aabcb0af2809b9ff`.
- Auth: `auth.py` `required_scope` — add `POST /api/memories/batch` → `memory:read`.
- Existing 403 helper: `_forbidden()` JSONResponse. Mirror as `_bad_request` / 412.
- Schema: `build_index_doc` / `public_view`; `version` is index-only (like
  `archived_at`), not R2 frontmatter.

## Open questions

None blocking. Empty result for a *valid* unknown project name is success
(filter applied). Empty `tag=` is invalid (400).
