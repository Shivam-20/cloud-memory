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

## Addendum: scope as an access boundary (2026-11-28)

The memory `scope` field (`global|project|agent|user`) was a label, not a
boundary: a `memory_access: "all"` token could read every `scope: user`
memory. Shipped behind a per-token flag, **`scope_acl` (default off → zero
behaviour change)**:

- `global` memories stay visible to every caller;
- `project` memories require the memory's project to be in the token's
  `allowed_projects` (empty allowlist ⇒ matches nothing, fail closed);
- `agent` memories are visible only to a token whose name matches the
  memory's `agent` field;
- `user` memories are visible only to their owner (`owner == token_id`).

Enforced in one place — `memory_mcp/access.py`: `memory_constraint()` adds
the Mongo `$or` branches to every list/search/stats/graph query, and
`within_limits()` mirrors the same predicate in Python so point reads (get /
download / history / restore / link / batch / merge) agree. Admin sessions
and `memory_access: "own"` identities are unaffected. Flip per token via the
UI checkbox or `PATCH /api/tokens/{id}` (`{"scope_acl": true}`); flipping it
off restores the old view immediately, no redeploy.

Tests: flag round-trip, old-DB column migration, and API pass-through in
`tests/test_api_tokens.py`. Still open from the original plan: a dedicated
`memory_constraint()` / `within_limits()` pairing test, the
`allowed_memory_scopes` read test in `tests/test_web_api.py`, and the MCP
`memory_get` denial test in `tests/test_mcp_authorization.py`. Moving
enforcement into `MemoryStore` remains a roadmap follow-up.

Token secrets are also PBKDF2-hashed now (salt + optional server pepper) with
a lazy legacy-SHA-256 migration — see `references/security.md`.

## References

- Store already accepts `metadata` (`store.py` `store`/`update`). CLI and MCP
  pass it; HTTP bodies do not.
- Tokens: `api_tokens.py` `memory_access` column migration pattern.
- Roadmap Phase 4: scoped tokens beyond own/all.
