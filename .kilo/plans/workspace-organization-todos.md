# Workspace Organization — Execution TODOs

Authoritative design: [workspace organization plan](1796416130082-workspace-organization-plan.md).
Phase gates and rollback flags: [phased task list](1796416130083-phased-task-list.md).

## Completed

- [x] Phase 0 — baseline and Mongo/R2 mutation safety.
- [x] Phase 1 — additive organization fields, gated dual-write, indexes, migration CLI, resumable backfill, and parity verification.
- [x] Workspace UI sample prototype reviewed; production UI remains untouched.

## Phase 2 — Authorization Prerequisite

- [x] Define and validate `workspace:manage` and `tag:manage`; require `memory:read`, and do not imply `memory:write`.
  - Verified: `tests/test_api_tokens.py::test_management_scopes_require_read_without_implying_write`; existing `memory:read` tokens retain their scope list.
- [x] Extend user records and admin create/edit/approval flows with `permissions`, `workspace_access`, and `allowed_workspaces`; admins always retain management permissions.
  - Verified: `tests/test_users.py` covers defaults, legacy records, normalization, and admin grants; `tests/test_signup_flow.py` covers create/edit/approval and denies grants from a signed-in non-admin.
- [x] Extend token create/edit/list APIs and UI-independent token services with the same workspace-access fields; migrate `allowed_projects` compatibly.
  - Verified: `tests/test_api_tokens.py` covers defaults, create/edit/list round-trips, legacy allowlists and `all`/`selected` semantics; `tests/test_sqlite_migration.py::test_tokens_db_imports_once_and_is_renamed` verifies legacy unrestricted-token compatibility.
- [x] Extend `AuthIdentity` and access helpers to form one canonical constraint for workspace allowlists, `__unassigned__`, tags, ownership, and scope ACL.
  - Verified: canonical Mongo/Python parity tests cover selected/all/empty workspace access, `__unassigned__`, tag and scope ACL conjunctions, own/all ownership, operation-scope denial, and resolved user grants; full pytest passes with 11 environment/display-dependent skips.
- [x] Apply the constraint centrally to every `MemoryStore` read/write entry point listed in the plan; preserve legacy behavior when the auth feature flag is off.
  - Verified: `tests/test_store_access_context.py` covers canonical workspace/tag filtering, scopes, list/search/stats/count/get/download/store/update/lifecycle/bulk/tag mutations/graph/duplicates/related/history/restore/purge; REST workspace-token coverage is in `tests/test_web_api.py::test_workspace_limited_token_is_enforced_at_store_boundary`; legacy REST/MCP restrictions remain covered. Full `pytest` passes with 11 environment/display-dependent skips.
- [x] Preserve OAuth restrictions and source identity: persist/revalidate workspace/tag/scope ACLs, keep source-token permissions independent, and align REST/MCP owner keys.
  - Verified: `tests/test_oauth.py` covers OAuth grant persistence/refresh and source-token live revalidation, `scope_acl`, live password-user role/workspace grants, `for_user` non-inheritance, and OAuth owner parity; REST/MCP all-access token create-owner parity is covered by `tests/test_web_api.py::test_empty_allowlist_keeps_own_and_all` and `tests/test_mcp_authorization.py::test_store_assigns_owner_and_write_allowlists`.
- [x] Return effective permissions and workspace access from `/api/me`; update policy checks for alternatives such as `tag:manage OR memory:write`.
  - Verified: admin, viewer, token, and OAuth `/api/me` tests cover effective scopes/capabilities and selected/all workspace responses; tag-manager-only legacy routes succeed while read-only callers receive 403.
- [x] Complete the authorization matrix and pass the Phase 2 gate before proceeding.
  - Verified: coverage includes admin, viewer/editor with and without explicit grants, own/all tokens, selected/all workspaces, OAuth, `__unassigned__`, and feature-flag-off legacy paths; full pytest passes with 11 environment/display-dependent skips.

## Completed: Phase 3 — Query / Write Semantics & Indexes

- [x] Workspace aliases/conflict rejection and archived-workspace filtering/write protection.
- [x] Tag registry validation, manager-only unknown-tag creation, and `tag_match=any|all`.
- [x] Omitted-field workspace defaults with structured warnings for blocked defaults.
- [x] Explicit index verification, canonical coverage, zero-drift parity, and full pytest gate.

## Completed: Phase 4 — Management Services & HTTP

- [x] Workspace CRUD/archive/unarchive, dry-run removal, bounded resumable archive/reassign/unassign operations, grant cleanup, and shared-view reconciliation.
- [x] Tag registry CRUD and bounded resumable archive/merge/detach; legacy routes return deprecation guidance and remain permission-compatible.
- [x] Private/shared saved-view CRUD, filter validation, access filtering, and organization bootstrap.
- [x] Leased/versioned idempotent operations, audited changes/migration runs, and admin-only diagnostics/hash-verified mutation recovery.
- [x] API scope mapping, contract/permission tests, retries after injected partial failure, and full pytest gate.

## Completed: Phase 5 — CLI & MCP Parity

- [x] Added CLI workspace, registry-aware tag, saved-view, and bounded bulk-edit commands; old tag rename/delete commands use registry-aware resumable operations when enabled.
- [x] Added `--workspace` to store/update/search/list/bulk and `--tag-match any|all` to search/list. `tag_match` is query-only; project remains compatible.
- [x] Added MCP workspace/tag/view management tools; remote calls enforce management scopes independently from memory write scopes. Existing MCP store/search/list support workspace/project and tag matching.
- [x] Preserved reviewed-hash organization migration and explicit mutation-recovery CLI paths; documented normalization, `__unassigned__`, permissions, and opt-in OAuth scopes/consent.
- [x] Focused CLI/MCP/OAuth/API-guide tests and full pytest gate pass.

## Completed: Phase 6 — Production State Safety

- [x] Created one serializer/parser (`static/memory-route-state.js`) for Memories URL state: workspace, tags, tag match, status, mode, sort, view (+ layout, legacy filters, pagination, unknown params).
- [x] Selections clear on workspace/filter/view/page changes (incl. back/forward); refresh and detail navigation keep them. Rows no longer nest checkbox/menu inside a button.
- [x] Gate: Node round-trip tests (9/9) and browser URL/selection/keyboard checks (36/36) pass. One pre-existing, unrelated MCP error-masking test failure is documented in `rd/workspace-organization-phase6.md`.

## Next: Phase 7 — Sample Prototype and Approval

### Phase 7 — Sample Prototype and Approval

- [x] Extended only sample assets with responsive workspace library, fake management/bulk flows, permission states, empty/error/archive/many scenarios, and theme states.
- [ ] Review the sample at desktop/mobile widths and obtain explicit approval before production UI edits.

### Phase 8 — Production UI Port (after Phase 7 approval)

- [ ] Port the responsive Memories-local rail and compact selectors; do not reuse `#app-menu`.
- [ ] Add permission-aware user/token controls and bulk organization actions.
- [ ] Gate: browser checks at 360/768/1440 px, both themes, keyboard behavior, and source-contract tests pass.

### Phase 9 — Migration and Rollout

- [ ] Back up data and run `memory repair --dry-run`; deploy with organization flags off.
- [ ] Enable dual-write, perform reviewed dry-run/hash approval, apply migration, and monitor checkpoints/errors.
- [ ] Verify coverage, ACL parity, active/archived query parity, counts, and unchanged R2/repair state.
- [ ] Enable canonical reads, then API/auth/UI flags only after parity is clean; document rollback and post-cutover evidence.

## Working rules

- Work in `.kilo/worktrees/tough-report`.
- Close each task only after its verification is observed; update the phased checklist at each gate.
- Keep production UI unchanged until Phase 7 approval and Phase 8.
- Do not commit or push unless explicitly asked.
