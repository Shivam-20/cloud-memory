# RD: Workspace organization — Phase 6 production state safety

## Goal

Make the Memories route a deterministic, shareable source of truth for workspace and query context before Phase 8 adds production organization controls. Loading, bookmarking, changing filters, paging, or opening a memory must preserve a coherent hash route, and bulk selection must never survive a change of result context. Fix the invalid list-row interactive nesting without changing the visual design.

## Scope

- In:
  - Add one pure parser/serializer for `#/memories/:id` filter state, with stable key ordering, defaults, validation, repeated tags, and legacy query compatibility.
  - State keys: workspace, tags, tag matching, lifecycle status, search mode, sort, selected saved-view id; preserve current q/type/scope/days/agent/page/page-size filters and the current list/graph layout.
  - Apply hash state to the existing UI controls and `/api/memories` request where the server already supports the field (`workspace`, repeatable `tag`, `tag_match`, `status`, `mode`, q/type/scope/days/agent/page/limit). Keep sort/view state round-trippable for the later controls; do not invent a new sort API or saved-view application flow in this phase.
  - Clear bulk selection when any result-context field changes, including workspace, filters, saved view, or page. Keep it on refresh and detail-only navigation.
  - Replace the Memories graph-list row's outer button with valid non-button markup while preserving keyboard selection, checkbox interaction, and action-menu behavior.
  - Add executable round-trip/state-transition tests and ensure the JS helper is served with correct cache busting and included in the built wheel.
- Out:
  - No workspace sidebar, tag picker, saved-view management UI, or production visual redesign; those are later phases and require the sample approval gate.
  - No server sorting, saved-view resolution, new API behavior, user persistence, or changes to other tabs' routing.
  - No changes to `sample-design.*`, database schemas, auth, or organization APIs.

## Acceptance criteria

- [x] AC1: A pure parser/serializer round-trips `#/memories/:id` for all listed route-state keys; repeated tags survive, absent defaults are omitted consistently, invalid enum/unsafe values fail closed to defaults, and unrelated parameters are not lost.
- [x] AC2: A bookmarked Memories route applies supported filters to the existing controls/state and sends the equivalent workspace/tags/tag_match/status/mode/pagination values to `/api/memories`; selecting a detail row preserves the active route state.
- [x] AC3: A change to workspace/filter/saved view/page clears every selected bulk id and updates its controls; refresh and detail-only selection do not clear it. Browser back/forward restores the URL-derived state and cannot revive stale bulk selection across changed contexts.
- [x] AC4: Memories rows contain no nested interactive controls; checkbox/menu actions remain independently operable, and keyboard Enter/Space selects a row without activating child controls.
- [~] AC5: Node-backed route-state behavior tests and relevant Python contracts pass; the full server suite, JS syntax, asset-version test, and wheel smoke pass.

## Constraints & invariants

- Keep legacy `#/memories/:id?q=...` routes and existing q/type/scope/days/agent/page_size values compatible.
- Use repeated `tags` entries in the hash; bridge them to repeated `tag` entries for the HTTP API. Do not collapse duplicate keys through `Object.fromEntries`.
- `view` means the saved-view identifier per the organization plan; list/graph presentation is stored separately as `layout` to avoid ambiguity.
- `sort` and `view` are opaque route state in this phase. Their controls/application are explicitly deferred to later UI work; never claim they alter results yet.
- Bulk selection is transient, not bookmark state; it is cleared on a result-context change, not serialized.
- Keep behavior accessible and preserve current visual styling; use valid HTML interactive semantics.
- No commit or push unless requested.

## References

- Authoritative checklist: `.kilo/plans/1796416130083-phased-task-list.md`, Phase 6 (single URL serializer/parser; clear selection on workspace/filter/saved-view/page; invalid nested button; route round-trip/selection tests).
- Locked organization URL contract: `.kilo/plans/1796416130082-workspace-organization-plan.md`, UI Workflow (hash is active filter source of truth; workspace/tags/tag-match/sort/selected saved view) and Compatibility Contract (workspace + repeated tags, `tag_match=any|all`).
- Existing route implementation: `server/memory_mcp/web/static/app.js:40-97` (`parseHash`, `setRoute`, `applyMemParams`, `routeFromHash`); current Memories query construction and pagination are in `app.js` around `loadMemories` (approx. lines 3983–4067).
- Existing bulk selection and invalid nesting: `app.js` around `memoryCardEl` (approx. lines 3648–3740); the graph row currently uses a `<button>` wrapper containing a checkbox and menu buttons.
- Existing controls: `server/memory_mcp/web/static/index.html:373-450`; API already accepts workspace, repeatable `tag`, `tag_match`, status, mode, and pagination at `server/memory_mcp/web/app.py:1997-2020`.
- Test conventions: `server/tests/test_reading_room_ui.py` asserts shipped static contracts; `.github/workflows/test.yml` runs pytest on Python 3.10–3.12 and wheel smoke. This RD adds Node only for the pure browser-state module tests.
- Browser APIs: use native `URLSearchParams.getAll()` / `.append()` for repeated values and `History.replaceState()`/`hashchange` for state navigation; no third-party router or URL library is introduced. Official references: MDN `URLSearchParams`, `History.replaceState`, and `Window.hashchange` (web fetch/search was attempted but the local search service returned Unauthorized; the implementation is confined to these standard browser APIs already used by the app).

## Open questions

- None blocking. The roadmap defines `view` as saved-view identity and `layout` as current list/graph presentation; unsupported saved-view resolution and sort execution remain intentionally out of scope.

## Task plan

1. [x] Implement and Node-test a pure route-state parser/serializer (AC1).
2. [x] Integrate route state with hash navigation, controls, API query, and selection invalidation; retain legacy routes (AC2, AC3).
3. [x] Correct Memories row semantics and verify pointer/keyboard behavior (AC4).
4. [x] Add source/API/cache-bust/wheel and CI checks as needed; run relevant plus full verification (AC5).

## Verification evidence (2026-12-09)

- AC1: `node --test server/tests/js/memory_route_state.test.mjs` — 9/9 pass (round-trip, stable order, repeated tags, legacy `tag`, fail-closed invalid values, extras incl. duplicates, API bridge, hash split/build, context key).
- AC2–AC4: Playwright (Chromium, 1440×900) against the real `index.html`/`app.js` with mocked `/api/*` — 36/36 checks pass: bookmarked state reaches controls + `/api/memories` (`workspace`, repeated `tag`, `tag_match`, status, mode, page/limit); canonical hash keeps unknown params; detail open keeps route + selection; refresh keeps selection; page/filter/workspace change clears it; back/forward restores URL state without reviving selection; rows are `div[role=listitem]` with sibling checkbox/open-button/menu (0 nested interactive), Space on checkbox only toggles, Enter/Space on the open button opens; legacy `#/memories/:id?q=&tag=&page_size=` canonicalises; tab round-trip keeps state; no page errors. Row screenshot visually identical to HEAD.
- AC5: `tests/test_memory_route_state.py` (Node runner + contracts), `test_web_api` asset-version/static tests, reading-room/PWA/UI-security contracts pass; JS `node --check` passes; wheel built and smoke-imported with `memory-route-state.js` packaged. CI runs `node --test` before pytest.
- AC5 caveat: full pytest has 1 failure, `test_mcp_authorization.py::test_organization_mcp_tools_require_management_scopes_without_implying_write`, reproduced identically on clean `4afd9b3` — mcp 2.3 masks non-`ToolError` exception text ("Error executing tool memory_view_create"). Pre-existing Phase 5 issue, unrelated to Phase 6; left for a separate fix.

## Implementation notes

- `memory-route-state.js` is the single parser/serializer (`parse`, `serialize`, `normalize`, `toApiParams`, `splitHash`, `toHash`, `contextKey`). app.js no longer flattens hash params with `Object.fromEntries`.
- Hash is source of truth: `routeFromHash` resets every control from the URL (absent = default) and canonicalises with `replaceState`; `loadMemories` writes the hash (push for discrete changes, replace for typing/layout/canonicalisation) and clears bulk selection on `contextKey` change; stale responses from a superseded context are dropped.
- Route-only `workspace`/`tags` show as clearable filter chips (existing chip style) so a bookmarked filter is never invisible; `sort`/`view` remain opaque route state.
- Fixed a pre-existing boot crash: `updateEndpointHint()` dereferenced the missing `#endpoint-hint`, so admin sessions threw before `routeFromHash()` and deep links never applied.
- Rollback: no runtime router flag was added (the checklist suggests one); rollback is reverting this change set. Flag can be added if required.
