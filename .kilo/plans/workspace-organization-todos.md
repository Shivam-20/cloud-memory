# Workspace Organization — Execution TODOs

Authoritative design: [workspace organization plan](1796416130082-workspace-organization-plan.md).
Phase gates and rollback flags: [phased task list](1796416130083-phased-task-list.md).

## Completed

- [x] Phase 0 — baseline and Mongo/R2 mutation safety.
- [x] Phase 1 — additive organization fields, gated dual-write, indexes, migration CLI, resumable backfill, and parity verification.
- [x] Workspace UI sample prototype reviewed; production UI remains untouched.

## Next: Phase 2 — Authorization Prerequisite

- [ ] Define and validate `workspace:manage` and `tag:manage`; require `memory:read`, and do not imply `memory:write`.
  - Verify: unit tests for valid/invalid scope combinations and existing token compatibility.
- [ ] Extend user records and admin create/edit/approval flows with `permissions`, `workspace_access`, and `allowed_workspaces`; admins always retain management permissions.
  - Verify: user API tests for defaults, explicit grants, and rejection of non-admin grants.
- [ ] Extend token create/edit/list APIs and UI-independent token services with the same workspace-access fields; migrate `allowed_projects` compatibly.
  - Verify: token tests for existing-token migration, `all` ignoring lists, and `selected` with empty list meaning no access.
- [ ] Extend `AuthIdentity` and access helpers to form one canonical constraint for workspace allowlists, `__unassigned__`, tags, ownership, and scope ACL.
  - Verify: constraint unit tests prove restrictions are ANDed with token own/all and memory read/write/delete scopes.
- [ ] Apply the constraint centrally to every `MemoryStore` read/write entry point listed in the plan; preserve legacy behavior when the auth feature flag is off.
  - Verify: endpoint/store tests cover list, search, stats, get, store, update, lifecycle, bulk, tags, graph, duplicates, and history.
- [ ] Preserve OAuth restrictions and source identity: persist/revalidate workspace/tag/scope ACLs, keep source-token permissions independent, and align REST/MCP owner keys.
  - Verify: OAuth regressions for dropped `scope_acl`, user-live access, token non-inheritance, and equal owner keys.
- [ ] Return effective permissions and workspace access from `/api/me`; update policy checks for alternatives such as `tag:manage OR memory:write`.
  - Verify: admin, user, token, and OAuth capability response tests plus route denial tests.
- [ ] Complete the authorization matrix and pass the Phase 2 gate before proceeding.
  - Verify: admin/viewer/editor with and without grants; own/all tokens; selected/all workspaces; OAuth; `__unassigned__`; full `pytest`.

## Remaining phases (execute in order and honor each gate)

### Phase 3 — Query and Write Semantics

- [ ] Add workspace alias resolution and conflicting `workspace`/legacy `project` rejection.
- [ ] Enforce archived-workspace defaults and reject writes/moves into archived workspaces.
- [ ] Validate tags against the registry; support `tag_match=any|all` with `any` as the compatibility default.
- [ ] Apply workspace defaults only to omitted fields and return structured warnings for blocked defaults.
- [ ] Add/verify compound indexes and a canonical coverage scan.
- [ ] Gate: shadow parity for every surface query is zero; full test suite passes.

### Phase 4 — Management Services and HTTP

- [ ] Implement workspace CRUD/archive and resumable archive/reassign/unassign removal.
- [ ] Implement tag registry CRUD and archive/merge/detach with legacy-route compatibility and warnings.
- [ ] Implement private/workspace-shared saved-view CRUD and access-filtered organization bootstrap.
- [ ] Add leased/idempotent operations, audit events, and admin-only hash-verified diagnostics/recovery.
- [ ] Gate: API contracts, authorization, retries, and partial-failure tests pass.

### Phase 5 — CLI and MCP Parity

- [ ] Add workspace, registry-aware tag, and saved-view management commands/tools.
- [ ] Extend search/list/store/bulk with workspace and tag-match inputs while retaining project compatibility.
- [ ] Document permissions, normalization, and `__unassigned__`; map OAuth scopes as opt-in only.
- [ ] Gate: CLI/MCP contract and scope-denial tests pass.

### Phase 6 — Production State Safety

- [ ] Create one serializer/parser for Memories URL state: workspace, tags, tag match, status, mode, sort, and view.
- [ ] Clear selections on workspace/filter/view/page changes and fix invalid nested interactive controls.
- [ ] Gate: URL round-trip and selection-clearing tests pass.

### Phase 7 — Sample Prototype and Approval

- [ ] Extend only sample assets for the approved workspace library workflows and all required responsive, permission, empty/error, archive, and theme states.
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
