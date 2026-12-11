# Workspace Organization — Phased Task List

Implementation checklist for `references`-level plan in `.kilo/plans/1796416130082-workspace-organization-plan.md`.

Goal: ship workspaces, tags, saved views, management tools and permissions **without breaking the running system**. Every phase is independently shippable behind a feature flag and has an explicit rollback.

Legend: `[ ]` pending · `[x]` done · `(Gate)` must pass before next phase.

---

## Phase 0 — Baseline & Mutation Safety

**Why:** existing bulk/tag/link/restore rewrites can leave Mongo/R2 divergence (stale ETag, lost rollback). Organization jobs must not rely on them.

- [x] Add per-memory `memory_mutations` journal with expected version/ETag, intended Mongo fields, old/new rendered-body hashes, and non-expiring prepared/written state
- [x] Fence R2 create/update/rollback with conditional `If-None-Match: *` / `If-Match`; reject stale concurrent writes
- [x] Migrate update, restore, merge, link/unlink, bulk edit, tag rename/delete to the versioned conditional path; archive after keeper merge commits
- [x] Mongo delete and purge use version/lifecycle CAS; R2 cleanup remains best-effort because conditional `DeleteObject` is unsupported
- [x] Add deterministic `recover_mutations`: old body clears; new body completes Mongo CAS; unknown hash remains quarantined; expose pending records in `repair_report` and explicit CLI recovery
- [x] Tests cover conditional writes, concurrent R2 winner preservation, recovery after Mongo failure, rollback guard, merge/tag/bulk/history/link/delete behavior
- [x] Full `pytest` passes after replacing stale UI and disabled-embedding assertions with assertions matching current behavior

**Rollback:** preserve `memory_mutations` records during any code rollback; never remove journals on deployment rollback. Conditional writes remain enabled because disabling them would remove safety and is not data-backward-incompatible.

---

## Phase 1 — Persistence & Dual-Write

**Why:** introduce canonical fields additively; never rewrite legacy data or R2 in the initial migration.

- [x] New collections + explicit indexes (not `ensure_once`): `workspaces`, `tag_definitions`, `saved_views`, `memory_mutations`, `organization_operations`, `schema_migrations` (`memory_mcp/organization.py`; explicit call only, not startup)
- [x] Memory index-only fields: `workspace_slug`, `tag_slugs`, `organization_schema_version` (no R2 frontmatter change; new docs initialize version 0)
- [x] Dual-write canonical + legacy in every writer via the shared `MemoryStore.store()` / versioned `update()` paths; cover REST, MCP, CLI, backup, mirror, notes import, history restore, merge, bulk edit, tag ops, and link/unlink. `MEMORY_ORG_DUAL_WRITE=1` enables it; legacy frontmatter is preserved on content-only edits.
- [x] Keep reads/ACLs on legacy fields (Shadow mode off)
- [x] `migrate-organization --dry-run` executes real normalization; emits mapping template + deterministic plan hash (projects/tags collisions, unresolved project-scoped/projectless, ACL changes)
- [x] `migrate-organization --apply --plan-hash <hash> [--mapping]`: deterministic defs, frozen bounded worklist + `_id` cursor/high-water mark, CAS on exact raw `project`/`tags`, durable error list; never call old `rename_tag`/`bulk_edit`/`_rewrite_frontmatter`/R2
- [x] `--resume <job-id>` / `--verify <job-id>` with atomic lease + `schema_migrations` checkpoints
- [x] Shadow comparator: legacy vs canonical query results, active/archived workspace/tag sets, ACL decisions → zero drift
- [x] (Gate) shadow diff zero for active+archived; `repair` output/R2 ETags unchanged (verified by migration and full-suite tests)

**Rollback:** `MEMORY_ORG_DUAL_WRITE=0` stops canonical writes instantly.

---

## Phase 2 — Authorization Prerequisite

**Why:** permissions and workspace access must exist before any workspace filter can be enforced.

- [x] Scopes: `workspace:manage`, `tag:manage` (require `memory:read`; do not imply `memory:write`)
- [x] Users: `permissions`, `workspace_access` (`all|selected`), `allowed_workspaces`; create/edit/approval APIs; only admins grant
- [x] Tokens: same fields; migrate `allowed_projects` → `allowed_workspaces`; `[]` = none for `selected`, `all` ignores list
- [x] `AuthIdentity` + `access.py`: one canonical constraint (workspace allowlists, `__unassigned__`, tags, ownership, scope ACL) ANDed with `memory_access` own/all and r/w/delete scopes
- [x] Centralize enforcement in `MemoryStore` entry points (list/search/stats/get/store/update/archive/delete/bulk/tag/graph/duplicate/history); verify canonical REST/store coverage and preserve legacy behavior with `MEMORY_ORG_AUTH=0`
- [x] OAuth: persist/revalidate workspace access + tag/scope allowlists + currently dropped `scope_acl`; keep source-token grants independent; align REST/MCP owner stamps
- [x] `/api/me`: effective scopes, workspace mode/list, management caps; policy helper supports alternatives (`tag:manage OR memory:write`)
- [x] Auth matrix tests (admin, viewer/editor ± grants, own/all tokens, restricted, OAuth, `__unassigned__`)
- [x] (Gate) zero regression; matrix green — full pytest passes with 11 environment/display-dependent skips

**Rollback:** `MEMORY_ORG_AUTH=0` keeps legacy paths.

---

## Phase 3 — Query / Write Semantics & Indexes

- [x] Workspace alias resolution (legacy `project` input → canonical slug); reject conflicting workspace+project. Verified by `test_workspace_alias_filters_conflicts_and_unassigned` and `test_workspace_alias_http_queries_writes_and_conflicts`.
- [x] Archived workspaces excluded from All/Search/Dashboard by default (explicit include flag); writes/moves into archived rejected. Verified by `test_archived_workspaces_are_hidden_by_default_and_not_writable` and full store/web API suite.
- [x] Tag registry validation; unknown tag auto-create only with `tag:manage`; `tag_match=any` default, `all` supported. Verified by `test_canonical_tag_writes_require_registry_or_tag_manage` and `test_tag_match_any_and_all`.
- [x] Workspace defaults applied only when caller omits field; blocked defaults omitted with structured warnings; explicit disallowed → 403. Verified by `test_workspace_defaults_apply_only_when_omitted_and_report_blocked_values`.
- [x] Compound indexes: `(workspace_slug, lifecycle, updated_at)`, multikey `tag_slugs`, `organization_schema_version` coverage scan; explicit create/verify. Verified by `test_explicit_indexes_create_and_verify_idempotently` and migration coverage checks.
- [x] (Gate) shadow parity zero for every surface query. Verified by migration verification tests asserting zero workspace/tag query, active/archived status, and ACL mismatches; full pytest passes.

**Rollback:** `MEMORY_ORG_CANONICAL_READ=0` forces legacy reads.

---

## Phase 4 — Management Services & HTTP

- [x] `GET/POST /api/workspaces`, `GET/PATCH /api/workspaces/{slug}`, `archive|unarchive`. Verified by `test_organization_management_crud_bootstrap_and_permissions`.
- [x] `POST /api/workspaces/{slug}/remove` with `action=archive|reassign|unassign`, dry-run summary, idempotency key, resumable result. Verified by `test_workspace_removal_dry_run_is_idempotent_and_resumes_batches` and `test_workspace_removal_retries_partial_failure`.
- [x] `/api/tags` create/detail/update + `remove` actions `archive|merge|detach`; legacy rename/delete accept `tag:manage OR memory:write` + deprecation/audit warning. Verified by tag CRUD, merge reference reconciliation, and `test_required_scope_map`.
- [x] `GET/POST /api/views`, `GET/PATCH/DELETE /api/views/{id}` (private + workspace-shared). Verified by organization CRUD/bootstrap tests.
- [x] Access-filtered organization bootstrap endpoint (workspaces+counts, pinned tags, views, migration state, permissions). Verified by organization CRUD/bootstrap test; diagnostics remain admin-only.
- [x] `organization_operations` resumable removal + tag merge/detach (leased versioned mutation; source grants removed, target never auto-granted). Verified by batched workspace removal and batched tag merge tests.
- [x] Admin-only diagnostics/recovery endpoints (hash-verified; unknown bodies quarantined). Verified by admin/token denial tests and existing hash-based mutation recovery tests.
- [x] Audit events for CRUD/migration/removal/grants (no bodies/secrets). Verified by route audit assertions and CLI migration audit emission.
- [x] (Gate) API contract + partial-failure tests

**Rollout / rollback:** new management routes are disabled unless `MEMORY_ORG_API=1`; set it to `0` to hide them. Run operations requiring memory rewrites only after `MEMORY_ORG_DUAL_WRITE=1` and the explicit organization indexes are installed.

---

## Phase 5 — CLI & MCP Parity

- [x] CLI: `memory workspaces`, `workspace-create|show|edit|archive|unarchive|remove`. Verified through CliRunner and bounded removal/resume service tests.
- [x] CLI: `tag-create|tag-edit|tag-merge|tag-archive` (old rename/delete commands route through registry-aware resumable operations when enabled). Verified in CLI contract tests and tag retry tests.
- [x] CLI: `memory views`, `view-create|view-update|view-delete`; workspace on store/update/search/list/bulk and `tag_match=any|all` on search/list. `tag_match` is query-only and intentionally does not apply to writes or explicit-ID bulk edits. Verified by CLI argument pass-through and end-to-end command tests.
- [x] CLI: `memory migrate-organization --dry-run|--apply --plan-hash|--resume|--verify`; `memory repair` pending-mutation resolve. Existing reviewed-hash, resume/verify, and explicit recovery behavior retained and contract-tested.
- [x] MCP: workspace/tag/view management tools; existing `memory_search|list|store` preserve workspace/project compatibility and list/search expose tag matching. Verified via tools/list, remote tool calls, and scope-denial tests.
- [x] Tool descriptions/docs: permissions, normalization, `__unassigned__`; OAuth scopes are supported opt-in, constrained by explicit user/source-token grants, and absent from defaults. Verified by OAuth and API-guide tests.
- [x] (Gate) CLI/MCP contract + scope-denial tests; full server pytest passes.

**Rollback:** set `MEMORY_ORG_API=0`; CLI calls and MCP organization operations fail closed. Migration apply refuses to write without an approved plan hash.

---

## Phase 6 — Production State Safety

- [x] One serializer/parser for all Memories URL state: `workspace, tags, tag_match, status, mode, sort, view`
- [x] Selection clears on workspace / filter / saved-view / page change
- [x] Fix invalid nested `<button><input checkbox>` while touching list
- [x] (Gate) `#/memories/:id?...` round-trip + selection-clear tests

**Rollback:** feature-flagged router.

---

## Phase 7 — Sample Prototype & Approval (parallel)

- [x] Modify only `sample-design.html` + `sample-design.css`: Memories-local library sidebar, workspace switching, tag any/all, private/shared views, compact selectors on Dashboard/Graph/Store, bulk bar, removal choices
- [x] Mobile sheet; light/dark; empty/loading/error; long names; many items; archived; restricted-user views
- [x] (Gate) explicit approval on `/sample` before any production UI change (approved for Phase 8 in `rd/workspace-organization-phase7.md`)

---

## Phase 8 — Production UI Port (after Phase 7 approval)

- [x] Memories-local responsive rail (never `#app-menu`), compact workspace selectors elsewhere
- [x] Scoped CSS appended at end of `reading-room.css` (`#tab-memories .mem-library*`)
- [x] User/token forms: permission toggles + workspace multi-select + effective preview
- [x] Bulk bar: move/unassign, add/remove tags, archive/unarchive, partial-failure summary + retry
- [x] (Gate) browser 360/768/1440, light/dark, keyboard; source-contract tests updated (evidence: `rd/workspace-organization-phase8.md`)

**Rollback:** `MEMORY_ORG_UI=0` hides new markup.

---

## Phase 9 — Migration & Rollout

1. [x] Deploy Phases 0–8 with all flags **off** (Legacy); deployed curated Phase 8 release `/opt/memory-releases/20261209-192225-phase8` and verified public readiness/UI flag-off.
2. [x] `MEMORY_ORG_DUAL_WRITE=1` (Shadow); enabled via `/etc/systemd/system/memory-ui.service.d/20-organization-rollout.conf` on OCI.
3. [x] `migrate-organization --dry-run --mapping /tmp/workspace-organization-mapping-proposal.json`; all 1 project and 42 tag collision groups explicitly map spelling variants to their canonical slugs; 0 unresolved, invalid, or ACL changes. Operator approved refreshed plan hash `e1ac447b46ca870c44cabf1e64561e331ee53ba35c068c2863f3518de24b1097`.
4. [x] Applied approved plan in bounded batches; 2,240 memories backfilled with 0 errors. Earlier hash `c4b9b0...` was abandoned after source drift during snapshot (1,500 snapshot items, 0 backfill); keep its checkpoint for audit.
5. [x] Canonical parity zero for active/archived workspace and tag queries; `--verify` reports 0 canonical missing/mismatch. Note: `MEMORY_ORG_CANONICAL_READ` is not implemented in the current code; do not set an inert flag. Canonical authorization is gated by `MEMORY_ORG_AUTH`.
6. [x] Enabled `MEMORY_ORG_API`, `MEMORY_ORG_AUTH`, `MEMORY_ORG_UI` via the OCI systemd drop-in; authenticated admin organization bootstrap returns 66 workspaces and memory list returns 2,186 active memories. Public page serves `data-memory-org-ui="1"`.
7. [ ] Track ongoing canonical-missing docs, shadow mismatches, operation failures in `/metrics`/admin status; authenticated token CRUD smoke was not run (no smoke token).
8. [x] Post-cutover verification: 2,240 memories (2,186 active, 54 archived), 0 canonical mismatches; `memory repair --dry-run` consistent with 2,240 Mongo docs and R2 objects, no missing/orphan/ETag mismatch/pending mutations; public readiness passes.

**Rollback:** set `MEMORY_ORG_UI=0`, `MEMORY_ORG_API=0`, `MEMORY_ORG_AUTH=0` in the OCI systemd drop-in and restart; retain `MEMORY_ORG_DUAL_WRITE=1` to keep canonical fields fresh (disable it only to stop canonical writes). No data restore. `MEMORY_ORG_CANONICAL_READ` is not implemented.

---

## Cross-cutting invariants (every phase)

- [ ] Never rewrite R2 or legacy `project`/`tags` in the initial migration
- [ ] Never run organization migrations at startup / lazy init
- [ ] CAS backfill against exact raw `project`/`tags`
- [ ] Fail closed on incomplete canonical ACLs (never treat unresolved non-empty as unrestricted)
- [ ] Operator plan-hash approval required before apply
- [ ] `memory repair --dry-run` before and after migration
- [ ] Full `pytest` (not selective) at every gate

## Suggested execution order & dependencies

`0 → 1 → 2 → 3 → 4 → 5` (server) · `6` before `8` UI actions · `7` approval gates `8` · `9` last.
Phase 0 is a hard prerequisite for any organization removal/merge/detach work.
