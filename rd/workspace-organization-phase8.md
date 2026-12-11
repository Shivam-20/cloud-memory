# RD: Workspace organization — Phase 8 production UI port

## Goal
Port the approved `/sample` organization prototype into production Memories, Dashboard, Graph, Store, and user/token forms, gated by `MEMORY_ORG_UI` (and requiring `MEMORY_ORG_API`).

## Scope
- In: `index.html`, `app.js`, `reading-room.css`, `/api/me` flag fields, `/api/organization.ui_enabled`, bulk unassign.
- Out: live migration (Phase 9), sample-only demo scenario controls, `#app-menu`.

## Acceptance
- [x] Memories-local library rail (All / Unassigned / workspaces / views / pinned tags); compact selectors on Dashboard, Graph, Store.
- [x] Mobile sheet (≤768px) with Escape/backdrop/close and focus return.
- [x] Permission-aware create/manage controls; user/token workspace access + management scopes + effective preview.
- [x] Bulk move/unassign/tags/archive/unarchive with partial-failure retry.
- [x] `MEMORY_ORG_UI=0` (default) hides new markup.
- [x] Source-contract tests and full pytest.

## Rollback
`MEMORY_ORG_UI=0` (or `MEMORY_ORG_API=0`) hides the production organization UI immediately.
