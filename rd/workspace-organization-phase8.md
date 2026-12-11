# RD: Workspace organization — Phase 8 production UI port

## Goal
Port the approved Phase 7 Memories-local workspace library into the live Memory UI, wiring it to existing organization APIs and route state while preserving existing behavior when the UI flag is off.

## Approval / design direction
The user's instruction “do remaining phase then” is treated as explicit approval to proceed with Phase 8 using the existing Phase 7 `/sample` design direction. Keep its Reading Room/Material language; do not redesign independently.

## Scope
- In: production markup in `server/memory_mcp/web/static/index.html`; UI/API/state wiring in `app.js`; scoped final overrides in `reading-room.css`; serve-time `MEMORY_ORG_UI` injection and relevant tests in `web/app.py`; focused UI/source/API tests; this RD and phase checklist.
- Out: schema/migration changes, migration execution, flag enablement on production, changing `styles.css`/`redesign.css`, unrelated admin redesign, commits/pushes unless needed for the explicitly requested release (deployment currently blocked by unreachable OCI SSH).
- Minimal API/service adjustment is in scope only where an existing endpoint cannot honor an explicit UI action: selected-memory unassign must use the existing `MemoryStore.update(unassign_workspace=True)` contract, with a regression test.
- Never change dormant `#app-menu`; the new library belongs only under `#tab-memories`.

## Existing implementation evidence
- Organization endpoints are guarded by `MEMORY_ORG_API`; bootstrap is `GET /api/organization` and returns access-filtered workspaces, tags, saved views, permissions, and migration state.
- Workspace CRUD/removal: `/api/workspaces`; `POST /api/workspaces/{slug}/remove` supports dry-run and resumable/idempotent operations.
- Tag registry: `/api/tags`, `/api/tags/{slug}`, `/api/tags/remove`; destructive merge/detach needs dual-write enabled.
- Saved views: `/api/views` CRUD; API validates visibility, filters, and workspace context.
- Memory list route state in `memory-route-state.js` already supports workspace, tags/tag-match, status, mode, sort, view, and page. `loadMemories()` clears selected IDs when the route context changes.
- Bulk edit accepts `ids`, `workspace`, `add_tags`, `remove_tags`, `scope`, `project`; response includes `updated`, `errors`, and `count`. Bulk archive/unarchive endpoints already exist. `MemoryStore.update()` supports `unassign_workspace=True`, but bulk edit does not expose it; add a narrow, tested pass-through for selected unassign.
- User create/update APIs accept `permissions`, `workspace_access`, and `allowed_workspaces`; token create/update APIs accept the same workspace access fields plus scopes/memory access.
- Current Memories view has no organization rail; user create and token forms do not yet expose workspace grants.

## Acceptance criteria
- [x] AC1: A Memories-local responsive library shows access-filtered All/Unassigned/workspace locations, saved views, and pinned/available tags; counts and empty/loading/error states reflect API results. No organization data is fabricated in production.
- [x] AC2: Selecting a library location, tag, saved view, or Any/All tag match updates the single canonical URL state; refresh/back/forward restore it; all existing Memory filters remain compatible; selection clears on context/page changes.
- [x] AC3: Existing compact workspace selectors on relevant surfaces (Dashboard, Graph, Store) synchronize with the same workspace context without altering global app navigation.
- [x] AC4: Workspace create/edit/archive/removal and saved-view create/update/delete are wired only to existing authorized APIs. Removal presents dry-run impact and an explicit action choice; resumable/partial results are explained and retryable; no operation is treated as complete before the server confirms it.
- [x] AC5: Selected-memory actions support move/unassign, add/remove tags, archive/unarchive, with clear affected-count confirmation, retained selection on failure, and per-item partial-failure summary/retry. Selected unassign must call the existing store unassign contract. Do not add a new destructive delete path to the organization bar.
- [x] AC6: User and token create/edit surfaces expose workspace access mode and accessible workspace multi-select. Effective access preview clearly distinguishes “all” from “selected (none)” and reflects the saved grant. Preserve unrelated permissions/scopes and current defaults.
- [x] AC7: `MEMORY_ORG_UI` defaults off and is injected into the served page safely; off hides/disables the Phase 8 UI and keeps the existing Legacy UI unchanged. On does not imply or enable `MEMORY_ORG_API`, `MEMORY_ORG_AUTH`, or `MEMORY_ORG_DUAL_WRITE`.
- [x] AC8: New controls are keyboard-operable, named/labeled, have visible focus, and preserve/restore focus in the mobile sheet and dialogs. Loading, empty, permission-denied, network-error, partial-failure, and success states are accessible.
- [x] AC9: Source-contract/unit tests cover flag-off/flag-on, endpoint payloads, route-state synchronization, selection invalidation, access-preview semantics, dry-run-before-remove, and partial failure. Existing tests continue to pass apart from the documented pre-existing MCP error-message mismatch below.
- [x] AC10: Browser verification at 360, 768, and 1440 px in light/dark; no horizontal overflow or console/network errors; keyboard pass for sheet, filters, and dialogs.

## Interaction contracts
- **Context navigation:** click or keyboard activation changes the route context and requests matching data; selection resets; Back/Forward restores the previous context. A failed request keeps the chosen URL context visible and shows an actionable error/retry.
- **Workspace removal:** first request is a dry-run summary only. User chooses archive/reassign/unassign; the confirmed operation uses a stable idempotency key, shows progress, and surfaces resumable/partial results. Cancel before confirmation has no server-side effect.
- **Bulk edits:** confirmation states selected count and destination/tags; pending controls disable; success removes completed IDs and reloads; item errors remain visible with retry where safe. Never claim rollback for committed items.
- **Permission editor:** “all” clears selected list; “selected” may intentionally have zero allowed workspaces. Effective preview must not imply inherited access. Save only explicit values; admins remain unrestricted.

## Constraints / invariants
- Use existing APIs and the `RouteState` module; do not duplicate URL parsing/serialization.
- Keep all CSS under `#tab-memories .mem-library*` or another explicit organization root, appended at the end of `reading-room.css`.
- Admin/user/token access is independent of UI visibility; the server remains authoritative. Do not infer permission from a hidden/disabled control.
- Never invoke a rewrite operation from page load. Keep workspace/tag merge/reassign gated by the server's existing dual-write/index checks.
- Avoid raw HTML interpolation for API data; use existing escaping/text-node patterns.
- No production flag changes, migration, or deployment until Phase 8 acceptance checks pass. After deployment, migration dry-run output and plan hash must be reviewed before apply.

## Verification evidence
- `node --check server/memory_mcp/web/static/app.js` passed.
- `server/.venv/bin/python -m pytest -q server/tests -k 'not test_organization_mcp_tools_require_management_scopes_without_implying_write'` passed (live integration/display tests skipped by their existing guards).
- Full-suite run has one pre-existing failure in `server/tests/test_mcp_authorization.py::test_organization_mcp_tools_require_management_scopes_without_implying_write`: shared-view authorization raises `OrganizationServiceError`, while the current MCP SDK surfaces only `Error executing tool memory_view_create`; the test expects the inner `workspace:manage` detail. `server.py`, `organization_service.py`, and that test were not changed for Phase 8.
- Browser verification used a local Playwright harness with mocked organization/memory APIs (`/tmp/p8-org-browser.mjs`; not committed): flag on/off; workspace and saved-view route state; create payloads; synchronized selectors; selected-none/all previews; dry-run followed by resumable partial removal; bulk partial failure and retry; loading, empty, 403, and network-error states; keyboard sheet/filter/dialog operation; light/dark at 360/768/1440. All checks passed with no horizontal overflow or uncaught console errors.
- Phase 9 step 1 deployed the curated Phase 8 runtime files to `/opt/memory-releases/20261209-192225-phase8` with all organization flags unset; public `/api/ready` passed and `/` served `data-memory-org-ui="0"`. Authenticated CRUD smoke was skipped because no smoke token was supplied.
- A non-mutating production `migrate-organization --dry-run` with the proposed 32 memory-to-workspace mappings completed: 2,211 memories (2,157 active, 54 archived), 0 unresolved, 0 invalid values, 0 ACL changes. Plan hash `6f185b12543f955cf44d7adca8ea465678d20fb0fb238f4ad0d24e0fb41ae617`; 1 project collision and 42 tag collision groups remain for review. The data snapshot grew by one memory since the initial dry-run, so this is the current hash. Report and draft mapping are under `/tmp/workspace-organization-dry-run-mapped-20261209.json` and `/tmp/workspace-organization-mapping-proposal.json`. At the time of this Phase 8 dry-run no migration was applied or flags enabled. Phase 9 subsequently applied the user-approved refreshed plan `e1ac447b46ca870c44cabf1e64561e331ee53ba35c068c2863f3518de24b1097`: 2,240 memories migrated with zero errors and clean parity/repair verification. The four organization flags are now on in the OCI systemd drop-in; public readiness and authenticated admin organization bootstrap pass. See the Phase 9 checklist for rollout status.

## References
- `.kilo/plans/1796416130082-workspace-organization-plan.md` — locked design, implementation order, API/test invariants.
- `.kilo/plans/1796416130083-phased-task-list.md` — Phases 7–9 and rollout order.
- `rd/workspace-organization-phase7.md` — approved sample design and browser evidence.
- `server/memory_mcp/web/static/memory-route-state.js` — canonical URL state.
- `server/memory_mcp/web/app.py` — organization bootstrap, workspace/tag/view/bulk APIs and root HTML serving.
- `server/tests/test_reading_room_ui.py`, `server/tests/test_ui_security.py`, and organization API tests.
- `references/deploy-oci.md` — production release and rollback process (OCI SSH currently timed out).

## Task plan
1. [x] Add the UI flag bootstrap and production organization markup; verify flag-off Legacy behavior.
2. [x] Implement access-filtered bootstrap loading, local rail, route-state filters, and synchronized context selectors.
3. [x] Wire workspace/view/tag management and safe dry-run/removal progress flows, including resumable operation keys.
4. [x] Wire bulk move/unassign/tag/archive actions and robust per-item partial-failure handling.
5. [x] Add workspace permissions to user/token create/edit forms and accurate effective previews.
6. [x] Add focused source/API/route tests; update Phase 8 checklist only with verified evidence.
7. [x] Run tests and browser matrix (360/768/1440; light/dark; keyboard; error/partial states), fix and repeat until green.
8. [x] Phase 9 preflight, approved migration, parity/repair verification, and flag rollout completed; authenticated token CRUD smoke and ongoing observability remain to do.
