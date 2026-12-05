# Workspace Organization Plan

## Goal

Promote the existing scalar `project` field into a first-class workspace system without breaking existing clients. Add normalized user-defined tags, workspace/tag filtering, private and shared saved views, bulk organization tools, and explicit user/token permissions across Web, HTTP, CLI, and MCP.

## Locked Decisions

- A workspace is a first-class version of the existing project concept. A memory belongs to zero or one workspace.
- Workspaces are flat; nesting and multi-workspace memories are out of scope.
- Public terminology becomes `workspace`, while legacy `project` fields, parameters, frontmatter, and CLI flags remain compatible during deprecation.
- Workspace slugs are normalized, immutable identifiers. Names, descriptions, colors, icons, defaults, and archived state are editable.
- Existing distinct non-null project values become workspace records through an explicit migration.
- Tags use one global registry. Workspaces can pin/favorite tags and define default tags.
- Existing tags are automatically normalized to lowercase slugs; a separate editable display label is retained. Collisions merge and de-duplicate.
- Initial normalization is additive and Mongo-only: existing raw `project`/`tags` and R2 frontmatter remain unchanged while canonical workspace/tag keys are backfilled into index-only fields. Historical frontmatter normalization is a separate maintenance-mode follow-up.
- Multi-tag filtering supports `any` (existing OR default) and `all` (AND).
- Add independent `workspace:manage` and `tag:manage` permissions to both API tokens and users.
- Management permissions require `memory:read` in token/user validation so managers can resolve definitions safely; they do not imply `memory:write`.
- Existing user roles remain the baseline. Admins always have both management permissions; viewer/editor users can receive explicit additional grants at creation/edit time.
- Add explicit `workspace_access: all | selected` plus `allowed_workspaces` to users and tokens. Existing principals migrate to `all`; newly created non-admin users/tokens default to `selected` with no workspaces until an admin intentionally assigns workspaces or chooses All.
- Restricted principals require an explicit reserved `__unassigned__` grant to access projectless memories.
- Unknown tags auto-create only for callers with `tag:manage`; other writers receive a field-level validation error.
- Unknown workspaces must be created explicitly. The trusted local CLI may ensure the cwd-derived workspace before storing; authenticated HTTP/MCP writes otherwise reject unknown workspace slugs unless the caller has `workspace:manage` and explicitly requests creation.
- Only admins and unrestricted principals with `workspace:manage` may create workspaces. Restricted managers may edit/archive only assigned workspaces and cannot expand their own access.
- Restricted principals with `tag:manage` may create tags and edit label/color/description. Rename, merge, archive, or detach is allowed only when all affected memories are accessible; otherwise an unrestricted manager/admin must perform it.
- Workspace removal asks the user to archive, reassign, or unassign. It never cascades memory deletion.
- Saved views may be private or workspace-shared. Any authenticated reader can own a private view; publishing/editing a shared view requires `workspace:manage` for an accessible workspace.
- Active workspace context applies to Dashboard memory metrics/recent items, Memories, Graph, tag counts, and Store defaults. Configure, Tokens, Users, and Audit remain global.
- Archived workspaces are excluded from normal All/Search/Dashboard results by default without changing their memories' lifecycle. Explicit include-archived-workspaces queries and direct authorized reads remain available; new writes/moves into archived workspaces are rejected.
- First UI direction: a Memories-local, Material-styled library sidebar containing All memories, Unassigned, workspaces, saved views, and pinned tags. Other memory surfaces show a compact active-workspace selector; mobile uses a navigation sheet.
- Bulk selection clears on workspace, filter, saved-view, or page changes so hidden selections cannot receive destructive actions.
- UI delivery is sample-first: build and approve `/sample` before modifying production `index.html` or `app.js`.

## Data Model

### `workspaces` collection

- `slug`: unique immutable lowercase kebab slug; reserve `__unassigned__`.
- `aliases`: normalized legacy project values accepted by compatibility inputs and resolved to the canonical slug.
- `name`, `description`, `color`, `icon`; validate bounded text, approved color tokens/hex values, and known icon identifiers. Never accept raw HTML, CSS, or remote icon URLs.
- For normalized project collisions, use the most frequently occurring raw project value as the initial name (deterministic lexical tie-break) and retain all variants as aliases.
- `status`: `active | archived`; `archived_at` when applicable.
- `pinned_tags`, `default_tags`, `default_scope`.
- `default_view_id`: optional reference to a workspace-shared saved view, avoiding a second embedded filter schema.
- `created_at`, `updated_at`, `created_by`, `updated_by`.
- Do not store memory counts; compute access-filtered counts from memories.

### `tag_definitions` collection

- `slug`: unique canonical lowercase key referenced by the memory's index-only `tag_slugs` array.
- `label`, `description`, `color`, `aliases`, `archived_at`.
- Preserve each pre-migration spelling as an alias. Counts remain derived and access-filtered.
- Normalization: trim, Unicode-normalize/casefold, collapse non-alphanumeric runs to `-`, trim separators, enforce non-empty bounded slugs, then de-duplicate collisions.
- For an approved collision group, choose the most frequently used raw spelling as the initial display label (deterministic lexical tie-break), retain every variant as an alias, and allow later label editing without changing the slug.

### Additive memory fields

- Add Mongo-only `workspace_slug`, `tag_slugs`, and `organization_schema_version` fields. Do not add them to R2 frontmatter in the initial migration.
- Retain raw `project` and `tags` as compatibility/portable Markdown fields. Existing records are not rewritten. New memories use canonical slugs in both representations; content-only edits preserve legacy raw values, while explicit workspace/tag edits write canonical slugs to Mongo and frontmatter through the normal versioned update path.
- New workspace-aware APIs return canonical `workspace` and `tag_slugs`; legacy `project` and `tags` responses remain available during deprecation.
- Query and authorization cut over to canonical fields only after shadow comparisons prove legacy and canonical result/ACL equivalence.

### `saved_views` collection

- `id`, `name`, `owner_principal`, `visibility: private | workspace`.
- Optional `workspace_slug`; required for shared views.
- Validated filter payload: query, workspace, tags, `tag_match`, type, scope, agent, time range, lifecycle status, search mode, sort, and view mode.
- `created_at`, `updated_at`; unique name per owner/visibility/workspace context.
- Add `archived_at` so views invalidated by workspace removal can be retained for inspection/repair instead of silently deleted.
- Deleting a user/token removes its private views. Shared views remain workspace assets with immutable creator/audit metadata.

### Required indexes

- Unique canonical slug indexes for workspaces and tag definitions; alias collision validation in the service/migration plan.
- Memories: `workspace_slug` with lifecycle/update sort support, multikey `tag_slugs`, and `organization_schema_version` for coverage scans.
- Saved views: owner/visibility/workspace/name lookup indexes.
- Unique migration plan/version and operation idempotency indexes; one `memory_mutations` journal per memory keyed by `_id` (Mongo's built-in unique index). No TTL expiry: ambiguous writes remain blocked until deterministic recovery or manual repair.
- Create and verify these explicitly during deploy/migration. Do not rely on the current best-effort lazy `ensure_once()` path, which logs and swallows setup failures.

### Principal changes

- Users: add `permissions: []`, `workspace_access`, and `allowed_workspaces` to Mongo records and create/edit/approval APIs. `permissions` is restricted to explicit management capabilities; memory capabilities remain role-derived.
- Tokens: add the management scopes plus `workspace_access`; accept canonical `allowed_workspaces`, migrate existing `allowed_projects`, and return both during compatibility.
- `workspace_access=all` ignores/clears `allowed_workspaces`; `selected` accepts canonical workspace slugs plus `__unassigned__`, and an empty list means no memory workspace access.
- Admins always have both management permissions. Viewer/editor users receive neither by default and may receive explicit grants. Only admins may grant permissions or workspace access.
- API tokens remain independent principals even when `for_user` is set; they do not inherit or live-intersect the associated user's permissions.
- OAuth password flows use the live user's role, explicit permissions, and workspace access. OAuth started from an API token uses the live source token's independent scopes/restrictions. Persist/revalidate workspace access, tag/scope allowlists, and the currently omitted `scope_acl` so OAuth never broadens access.
- Fix the existing REST OAuth owner mismatch (`alice` versus `oauth:alice`) in the same authorization prerequisite so REST and MCP stamp the same owner key.
- Advertise management scopes as opt-in OAuth scopes with consent copy; they are never included in default client scopes.
- Use stable principal keys (`user:<username>`, `token:<id>`, `oauth:<username>`) for saved-view ownership and audit details.

## Authorization and Store Boundaries

1. Extend `memory_mcp/access.py` so workspace allowlists, `__unassigned__`, tag allowlists, ownership, and optional scope ACL produce one canonical constraint.
2. Move enforcement into `MemoryStore` entry points rather than relying on parallel web-layer filters. Pass a structured access context into list/search/stats/get/store/update/archive/delete/bulk/tag/graph/duplicate/history operations.
3. Admin/unrestricted principals see all workspaces. Restricted principals may only filter, read, create, or move memories into allowed workspaces; explicit disallowed filters return 403.
4. Workspace access is ANDed with existing `memory_access` (`own|all`), tag/scope allowlists, optional scope ACL, and read/write/delete scopes. `memory_access=own` never becomes broader because a workspace is allowed; `all` still respects selected workspaces.
5. Applying an existing workspace/tag to a memory requires `memory:write` and access to it. Definition CRUD requires the corresponding management permission.
6. Workspace/tag/saved-view APIs must filter definitions and derived counts to the caller's accessible workspaces; they must not leak hidden names or counts.
7. Audit workspace/tag/view CRUD, migration runs, bulk moves, permission grants, and removal decisions without logging memory bodies or token secrets.
8. Workspace defaults apply only when the caller omits those fields. Blocked default tags/scopes are omitted with structured warnings; explicitly submitted disallowed values still return 403.
9. `scope=project` requires a workspace on all new writes. Legacy project-scoped/projectless memories must be explicitly mapped to a workspace or changed to another scope before migration can complete.

## Compatibility Contract

- Retain existing raw `project`/`tags` fields and R2 frontmatter during compatibility. Add canonical Mongo-only `workspace_slug`/`tag_slugs`; new writes use canonical slugs in both representations, while historical objects keep their original human-readable frontmatter until the separate reconciliation phase.
- Accept `workspace`/`workspace_slug` in new HTTP, CLI, and MCP interfaces. Continue accepting `project`; reject requests that supply conflicting workspace and project values.
- Continue returning legacy `project`/`tags` and add canonical `workspace`/`tag_slugs` during the deprecation period.
- Keep existing tag endpoints operational. Map rename/delete onto registry-aware merge/archive behavior and document deprecation where semantics differ.
- Preserve `tag_match=any` as the default so existing repeated `tag` queries keep OR behavior.
- Normalize existing project values to workspace slugs in the new index field, retain originals as workspace aliases, and merge collision groups only after the operator approves the dry-run plan hash. Legacy inputs resolve through aliases; new workspace responses use canonical slugs.
- For one compatibility release, legacy tag rename/delete routes accept `tag:manage OR memory:write` and emit deprecation/audit warnings. New registry routes require `tag:manage`; the legacy exception is removed after grants are reviewed.
- Workspace/tag removal must reconcile every reference. Tag merge/detach updates workspace defaults/pins, saved-view filters, and token/OAuth tag ACLs; archive keeps existing references but blocks new assignments. Workspace reassign/unassign removes obsolete source grants but never auto-grants the target or `__unassigned__`; dry-run lists principals that will lose access.
- Workspace archive keeps shared/private views but hides workspace-shared views by default. Reassign moves shared views only after resolving target-name conflicts. Unassign archives shared views and clears default-view references; private views become stale and prompt their owner to repair or delete them.

## API and Client Surface

### HTTP

- `GET/POST /api/workspaces`; `GET/PATCH /api/workspaces/{slug}`.
- `POST /api/workspaces/{slug}/archive|unarchive`.
- `POST /api/workspaces/{slug}/remove` with `action=archive|reassign|unassign`, optional target, dry-run summary, idempotency key, and a resumable operation result.
- Extend `/api/tags` with create/detail/update and `remove` actions `archive|merge|detach`, while retaining current list/rename/delete compatibility routes.
- `GET/POST /api/views`; `GET/PATCH/DELETE /api/views/{id}`.
- Extend memory list/search/stats/graph/store/update/bulk bodies with `workspace` and `tag_match`.
- Expose one access-filtered organization bootstrap endpoint for the sidebar: workspaces with counts, pinned tags, saved views, active migration state, and permissions.
- Extend `/api/me` with effective scopes, workspace access mode/list, and management capabilities so the UI never guesses from role names.
- Replace the single-scope route map with a policy helper that can express alternatives during the compatibility release without making unrelated admin-cookie routes bearer-accessible.
- Add admin-only organization/mutation diagnostics and recovery endpoints; recovery may complete/abort only when the R2 body matches a recorded old/new hash, while unknown bodies remain quarantined for explicit manual repair.

### CLI

- Follow the existing flat Typer convention: add `memory workspaces`, `workspace-create|show|edit|archive|unarchive|remove`.
- Add registry-aware `tag-create|tag-edit|tag-merge|tag-archive` while preserving existing tag commands as aliases.
- Add `memory views`, `view-create|view-delete` and workspace/tag-match options to search/list/store/bulk commands.
- Add `memory migrate-organization --dry-run [--mapping <file>]`, `--apply --plan-hash <hash> [--mapping <file>]`, `--resume <job-id>`, and `--verify <job-id>` with structured progress and collision reporting. Apply rejects unresolved records when no mapping is supplied.
- Extend `memory repair` with pending-mutation inspection and deterministic resolve commands; never offer a force-clear that discards an unknown R2 state.

### MCP

- Add focused tools for workspace list/create/update/archive, tag list/create/update/merge, saved-view list/create/update/delete, and bulk organization.
- Extend `memory_search`, `memory_list`, and `memory_store` with workspace terminology and `tag_match`, keeping project compatibility.
- Tool descriptions must state permission requirements, normalization behavior, and `__unassigned__` semantics.

## Migration and Failure Safety

1. Add repositories/indexes and dual-write support for canonical workspace/tag fields across every writer: REST, MCP, CLI, backup/mirror/notes import, history restore, merge, bulk edit, tag operations, and link-related frontmatter rewrites. Keep reads and ACLs on legacy fields initially.
2. Implement `migrate-organization` as explicit, resumable, idempotent, and Mongo-only. Never run it during app startup or lazy repository initialization.
3. Dry-run executes the real normalization code and reports project/tag mappings, collision groups, invalid values, duplicate tag arrays, active/archived counts, token/user/OAuth restriction changes, unresolved project-scoped/projectless memories, and proposed indexes. It emits a mapping template plus deterministic plan hash.
4. Apply requires the approved plan hash, creates deterministic workspace/tag definitions, then scans memories by stable `_id` with a recorded high-water mark. CAS each update against the exact raw `project` and `tags`; on a miss, reread/recompute/retry, then persist the item to a durable error list.
5. Backfill only `workspace_slug`, `tag_slugs`, and `organization_schema_version`. Do not call existing `rename_tag()`, `bulk_edit()`, `_rewrite_frontmatter()`, or R2 during this migration.
6. Migrate parallel canonical ACL references in API tokens, OAuth codes/tokens, and users. If canonical ACLs are incomplete, fail closed to the legacy exact-string restriction; never treat an unresolved non-empty allowlist as unrestricted.
7. Run shadow comparisons for legacy versus canonical query results, tag counts, workspace counts, and authorization decisions across representative/generated identities. Cut reads/ACLs over only with complete coverage and zero unresolved collisions/errors.
8. Store migration checkpoints in `schema_migrations` with phase, plan hash, stable cursor/high-water mark, atomic lease, counts, and bounded error IDs. Checkpoint after durable batches; resume must be harmless.
9. Store user-triggered workspace/tag removal work separately in `organization_operations` with unique idempotency keys, state, cursor, counts, and bounded errors. API/CLI clients execute one bounded batch at a time and call continue/resume; do not introduce a fragile in-process worker.
10. Use R2 conditional `PutObject` (`If-Match` for updates/rollback, `If-None-Match: *` for create) as the cross-process fencing primitive. Cloudflare R2 supports these conditions; a Mongo lease alone cannot fence a stale in-flight object write.
11. Before update, insert one durable `memory_mutations` journal per memory with expected version/ETag, intended index patch, and SHA-256 of old/new rendered bodies. The unique `_id` blocks concurrent updates until commit/rollback/recovery. No timeout or TTL releases a journal while R2 outcome is uncertain.
12. After a successful R2 write, commit Mongo with version+ETag CAS, then clear the journal. If Mongo commit fails, restore the old object only with `If-Match` on the ETag written by this operation; clear the journal only after successful rollback.
13. Recovery fetches and hashes current R2: old hash clears an uncommitted operation; intended-new hash completes Mongo CAS using journaled fields plus parsed content/current ETag; any third hash remains journaled and quarantined for manual repair. `repair_report` surfaces pending journal IDs and CLI `repair --apply --recover-mutations` runs deterministic recovery.
14. Replace unsafe bulk/frontmatter helpers with the conditional, journaled update path so changes expose per-item conflicts and retry safely. New creates retain create-once R2 protection. Source and target workspaces must be accessible and active; unassign requires `__unassigned__` access.
15. R2 does not support conditional `DeleteObject`; delete/purge therefore use Mongo version/lifecycle CAS first, then delete R2. Conditional create/update rules prevent a stale updater from recreating an object after deletion; orphan cleanup remains visible in `repair_report`.
16. Removal dry-run includes dependent ACLs, shared/private views, workspace defaults, tag pins, and target-name collisions. Source allowlist entries are removed at completion; target access is never granted implicitly.
17. Before migration: produce an export backup and run `memory repair --dry-run`. After migration: verify canonical coverage and confirm `repair` output/R2 ETags are unchanged, because the backfill must not touch R2.
18. Full historical R2/frontmatter normalization is out of this release. Plan it later as a maintenance-mode job that blocks writes, rewrites sequentially, updates Mongo ETag/bytes/version, verifies, then reopens writes.

## UI Workflow

### Prototype gate

1. Modify only sample assets (`sample-design.html`, `sample-design.css`, and related sample mock data/plan docs) for the first pass.
2. Prototype desktop and mobile Memories-local library sidebar, workspace switching, tag any/all filtering, private/shared saved views, compact workspace controls on Dashboard/Graph/Store, create/edit dialogs, permission-disabled states, bulk move/retag, and removal choices.
3. Include light/dark themes, empty/loading/error states, keyboard focus, long names, many workspaces/tags, archived items, and restricted-user views.
4. Obtain explicit approval before touching production `index.html`, `app.js`, or production CSS.

### Production behavior after approval

- Sidebar: All memories, `__unassigned__`, active workspaces with accessible counts, saved views, and pinned tags; archived workspaces live in Manage Workspaces. Do not reuse the dormant global `#app-menu`.
- Mobile: sidebar becomes a sheet; active workspace remains visible in the Memories toolbar.
- The URL/hash is the active filter source of truth. Persist only a per-principal last workspace fallback, validate it against the bootstrap response after every login/token change, and fall back to All or an empty-access state rather than exposing a previous principal's selection.
- Tag filter: searchable multi-select chips plus Any/All segmented control; URL/hash state includes workspace, tags, match mode, sort, and selected saved view.
- Archived tags remain visible on memories and may be explicitly filtered, but are excluded from new-assignment pickers and workspace defaults.
- Store/edit forms: workspace selector, registry-backed tags, workspace defaults, permission-aware creation, and field-level unknown/disallowed errors.
- User/token forms: workspace/tag management permission toggles and accessible-workspace multi-select; show the effective permission preview.
- Bulk bar: move/unassign workspace, add/remove tags, archive/unarchive, partial-failure summary, and retry failed items.
- Dashboard/Graph/tag counts follow active workspace context; global administration tabs do not.

## Rollout and Rollback States

1. **Legacy**: deploy new collections, fields, scopes, dual-write logic, migration tooling, and hidden sample/production UI code; all reads and ACLs still use raw `project`/`tags`.
2. **Shadow**: after backfill, execute canonical queries/ACL decisions alongside legacy behavior, record bounded mismatch metrics/audit diagnostics, but return legacy results.
3. **Canonical**: set a durable organization schema/read-mode marker only after coverage, collisions, ACL references, and shadow comparisons are clean. Enable workspace UI and canonical filters.
4. Restricted identities fail closed on any canonical-missing document after cutover. Admin diagnostics expose unmigrated IDs/counts without leaking them to restricted callers.
5. Rollback changes the durable read mode back to Legacy while keeping dual-write enabled. Because the initial migration never changes R2 or raw fields, rollback requires no data restore.
6. Do not remove raw fields, compatibility parameters, or alias resolution in this release. Track canonical-missing documents, shadow mismatches, operation failures, and migration state in `/metrics`/admin status.

## Implementation Order

1. **Green baseline**: resolve the seven known master-suite failures and record the passing test count before feature changes; do not hide them with selective test runs.
2. **Sample prototype and approval**: library sidebar and all critical interaction states; no production UI changes.
3. **Persistence and mutation safety**: add the shared per-memory lease/versioned R2 mutation primitive and migrate existing bulk/tag/link/restore paths before organization jobs rely on them.
4. **Dual-write layer**: Mongo repositories, canonical index-only memory fields, indexes, validation/normalization helpers, all writer/import/restore paths, principal schema migrations, operation checkpoints, and compatibility serializers.
5. **Authorization prerequisite**: new scopes, user grants, explicit workspace access mode, OAuth restriction persistence, OAuth owner consistency, `__unassigned__`, `/api/me` capabilities, and centralized store enforcement.
6. **Query/write semantics**: workspace aliasing, archived-workspace defaults, tag registry validation, any/all matching, workspace defaults/warnings, stats/graph/count scoping, and compound indexes.
7. **Management services and HTTP**: workspace/tag/view CRUD, resumable removal operations, bootstrap endpoint, audit events, and one-release legacy tag authorization.
8. **CLI and MCP parity**: management commands/tools, OAuth scope mapping, help/schema documentation, and compatibility aliases.
9. **Production state safety**: implement one serializer/parser for all Memories URL filters (workspace, tags/match, status, mode, sort, view) and clear selection on every context/page change before adding real sidebar actions.
10. **Production UI port**: only after sample approval; wire real APIs with a Memories-local responsive rail, compact context selectors elsewhere, scoped Material CSS appended after current overrides, and no reuse of `#app-menu`.
11. **Migration and rollout**: deploy dual-write/shadow-read compatibility, backup, dry-run/mapping and plan-hash approval, additive Mongo backfill, ACL migration, parity verification, canonical read cutover, then enable the organization UI.

## Primary Code Boundaries

- Data/write paths: `server/memory_mcp/schema.py`, `store.py`, `access.py`, `backup.py`, `mirror.py`, `notes_import.py`; add focused organization repositories and migration modules rather than enlarging `web/app.py` further.
- Identity/auth: `web/users.py`, `web/api_tokens.py`, `web/auth.py`, `web/oauth.py`, `web/oauth_store.py`, `sqlite_migration.py`.
- Interfaces: `web/app.py`, `cli.py`, `server.py`, `web/api_guide.py`, and MCP/schema documentation.
- Sample-first UI: `web/static/sample-design.html` and `sample-design.css` only until approval.
- Production UI after approval: Memories/user/token markup in `web/static/index.html`, state/API wiring in `app.js`, and narrowly scoped final overrides in `reading-room.css` (not the dormant `#app-menu`).
- Tests: extend store/access/token/user/OAuth/web API/MCP suites, add organization migration tests, repair stale `test_reading_room_ui.py` contracts, and add browser-level responsive coverage because current source-string tests cannot validate computed layout.

## Validation

- Unit tests for slug/tag normalization, collisions, aliases, immutable workspace slugs, reserved identifiers, default application, and saved-view validation.
- Migration tests for dry-run purity, plan-hash rejection, stable-cursor idempotency, atomic lease/resume after injected Mongo failure, CAS retries, collision approval, token/user/OAuth ACL migration, shadow parity, and proof that R2/frontmatter/ETags are untouched.
- Mutation tests for two concurrent writers, conditional write rejection, interruption before/after R2 write, old-hash clearing, new-hash completion, third-hash quarantine, stale version attempts, and bulk retry without double application.
- Authorization matrix covering admin, viewer/editor with and without extra grants, own/all tokens, workspace-restricted users/tokens, OAuth identities, and `__unassigned__`.
- Include regressions proving source-token OAuth preserves `scope_acl`, password OAuth reads live user access, API-token `for_user` does not imply inheritance, REST/MCP owner keys match, restricted managers cannot self-expand, and management scopes require `memory:read` for user-facing clients.
- API tests for legacy project compatibility, conflicting project/workspace rejection, any/all tags, hidden-definition non-disclosure, permission grants, CRUD, removal choices, and partial bulk failures.
- CLI/MCP contract tests for every new command/tool and scope denial.
- UI tests for sidebar/filter URL restoration, private/shared views, effective permissions, workspace defaults, bulk actions, archived workspaces, mobile sheet, keyboard access, and both themes.
- Verify selection clearing, invalid nested interactive controls, legacy/global menu isolation, and sidebar collapse below the three-column desktop breakpoint.
- Run the full pytest suite and resolve the currently known seven baseline failures rather than accepting a newly green subset.
- Run browser verification at approximately 360, 768, and 1440 px, with console/network checks and slow/error response simulations.

## Out of Scope

- Nested workspaces, multi-workspace membership for one memory, workspace-specific tag namespaces, and cascading memory deletion.
- Full tenant isolation, billing, organization/team hierarchy, or replacing Mongo/R2 with per-workspace backends.
- Drag-and-drop dashboard composition or a frontend framework rewrite.
- Historical R2/frontmatter canonicalization in the initial release; it requires a separately reviewed maintenance-mode migration.
