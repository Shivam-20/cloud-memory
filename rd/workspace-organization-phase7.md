# RD: Workspace organization — Phase 7 sample prototype

## Goal
Complete the static `/sample` prototype for workspace organization so the full desktop/mobile interaction model and important edge states can be reviewed and approved before any Phase 8 production UI port.

## Scope
- In: only `server/memory_mcp/web/static/sample-design.html`, `sample-design.css`, and plan/RD docs. Fake data and client-only interactions. Reuse the existing Reading Room/Material visual language and the already-started Memories-local rail.
- Out: production `index.html`, `app.js`, production CSS/API/backend, real persistence, actual organization mutations, commits/pushes. Phase 8 remains blocked until explicit user approval.

## Acceptance criteria
- [x] AC1: `/sample` demonstrates an interactive Memories-local library: All, Unassigned, workspaces, saved views, pinned tags, workspace selection and Any/All tag matching; context selectors on Dashboard, Graph, and Store stay synchronized.
- [x] AC2: The mock demonstrates bulk selection/actions and explicit removal choices (move memories, unassign, archive workspace/tag) without implying destructive real operations; private/shared saved view and workspace create/edit dialogs are represented.
- [x] AC3: Admin and restricted-user views visibly distinguish allowed/disabled management actions; long names, many items, archived items/tags, loading, empty and error states can be previewed.
- [x] AC4: Mobile library opens as an accessible sheet, closes via close button/Escape/backdrop, and preserves focus; layouts remain usable at 360/768/1440px and light/dark themes.
- [x] AC5: All sample-only interactions work in Chromium, with no console errors, horizontal overflow or keyboard traps. Only sample assets and plan docs change.
- [x] AC6: Presented the sample direction; the user approved continuing with “do remaining phase then,” authorizing the Phase 8 production port.

## Constraints & invariants
- Sample-first project policy; Phase 8 production port requires explicit approval.
- Treat all data and actions as fake. Use confirmation language and no network/API calls.
- Preserve unrelated dirty work from Phase 6; don't commit or push.
- Use existing CSS variables/tokens and the existing navigation, card, dialog, and Reading Room patterns.

## References
- Locked UI workflow and prototype gate: `.kilo/plans/1796416130082-workspace-organization-plan.md`, `UI Workflow` (desktop/mobile library, compact selectors, dialogs, bulk actions/removal, themes/states, approval before production).
- Phase checklist: `.kilo/plans/1796416130083-phased-task-list.md`, Phases 7–8.
- Existing prototype entry: `server/memory_mcp/web/static/sample-design.html`; current prototype-only rules/interactions: `sample-design.css` and inline sample script.
- Project UI constraints: `AGENTS.md` (sample-only until approval; production UI must remain unchanged).
- UI direction: extend the current workspace rail and Material/Reading Room design already in sample assets; no parallel visual redesign.

## Design decision
The repo already contains a starter prototype with the left Memories-local rail, workspace controls, tag Any/All, and mobile drawer. Continue that established direction rather than introducing alternatives. The user delegated design choices (“you do best”); this is still a prototype-only choice, not approval to port to production.

## Verification evidence (2026-12-09)

- Chromium exercised sample interactions at 1440×1000, 768×1024, and 360×800; zero horizontal overflow and zero page errors at all widths.
- Verified create-workspace, private/shared saved-view, safe bulk-removal choices, Store workspace selector synchronization, workspace removal dry-run choices/dependency count, tag Any/All `aria-pressed`, and light/dark toggle.
- Verified Loading, Empty, Error, Archived, Many/long names, and Restricted scenarios; restricted management controls disable and standard restores them.
- Mobile drawer receives dialog semantics, Escape closes it, and focus returns to the trigger.
- The sample preview is served locally at `http://127.0.0.1:8765/sample-design.html` (sample assets only).

## Task plan
1. [x] Inspect existing prototype at 360/768/1440 and light/dark; list real gaps (AC1, AC4).
2. [x] Add fake interaction flows, dialogs, state toggles, and permission/removal scenarios in sample files only (AC1–AC3).
3. [x] Exercise interactions and viewport/theme states in Chromium; fix issues and record evidence (AC4–AC5).
4. [x] Show the sample preview and request explicit approval. User approved proceeding with Phase 8; record is in `rd/workspace-organization-phase8.md` (AC6).
