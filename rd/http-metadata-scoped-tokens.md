# RD: HTTP metadata + scoped tokens

## Goal

HTTP store/update can write `metadata`. An API token can be limited to a
project set, a tag set, and a memory-scope set (`global|project|agent|user`),
on top of existing `memory_access` own|all and read/write/delete scopes.

## Scope

- In: `metadata` on POST/PATCH `/api/memories`. Token fields
  `allowed_projects`, `allowed_tags`, `allowed_memory_scopes` (JSON lists,
  empty = unrestricted). Enforced on list/search/stats/get/batch/store/update/
  delete/archive and tag/graph/duplicate queries.
- Out: deploy, SSO, turning rate limits on.

## Acceptance criteria

- [x] AC1: POST metadata round-trips on GET; PATCH replaces metadata.
      Verified by `test_http_metadata_round_trip` (2026-10-25).
- [x] AC2: A token limited to `project=memory` lists only that project and
      gets 403 on another project's memory.
      Verified by `test_project_limited_token`.
- [x] AC3: Empty allowlists keep today's own/all behavior.
      Verified by `test_empty_allowlist_keeps_own_and_all`.
- [x] AC4: Store into a disallowed project is 403. Asking for a disallowed
      project filter is 403.
      Verified by `test_project_limited_token`.

## Constraints

- `memory_access` own|all stays. Allowlists AND with it.
- Admin cookie sessions are not allowlisted.
- Tag match is OR (memory has any allowed tag).

## References

- Store already accepts `metadata` (`store.py` `store`/`update`). CLI and MCP
  pass it; HTTP bodies do not.
- Tokens: `api_tokens.py` `memory_access` column migration pattern.
- Roadmap Phase 4: scoped tokens beyond own/all.
