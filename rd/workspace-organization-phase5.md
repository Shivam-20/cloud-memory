# RD: Workspace Organization — Phase 5 CLI & MCP Parity

## Goal

Make the Phase 4 organization capabilities usable from the local `memory` CLI and MCP tools, while preserving the existing memory operations and compatibility behavior. CLI/MCP management surfaces must not bypass organization permissions, normalization rules, or resumable-operation safety.

## Scope

- In: workspace list/create/show/edit/archive/unarchive/remove; registry-aware tag list/create/edit/archive/merge; saved-view list/create/delete (and update where the tool/CLI contract supports it); CLI workspace/tag-match inputs; MCP management tools and workspace/tag-match search/list/store support; migration/repair CLI contracts already implemented; opt-in OAuth management scopes and clear MCP descriptions.
- In: a reusable service boundary where needed so CLI, MCP, and HTTP share validation and mutation behavior rather than duplicating complex operations.
- Out: production or sample UI, rollout/migration execution against live data, historical R2/frontmatter rewrites, new bulk UI/API semantics, and changing existing role defaults or granting organization scopes by default.

## Acceptance criteria

- [x] AC1: `memory --help` exposes organization commands; top-level and command help document the feature gate, local trusted mode, normalized identifiers, and `__unassigned__`. Verified by CliRunner help checks.
- [x] AC2: CLI workspace and tag CRUD resolve canonical slugs/aliases, enforce validation, and reject invalid/archived assignments. Verified by service/CLI CRUD and alias tests.
- [x] AC3: CLI workspace removal and tag merge/archive use bounded, idempotent operations; retries resume after injected failures without duplicate mutations. Verified by CLI removal and service retry tests.
- [x] AC4: CLI saved-view list/create/update/delete honors private/workspace visibility and validates canonical workspace/tag filters. Verified by CLI CRUD and service tests.
- [x] AC5: Store/update/search/list accept `--workspace` and preserve `--project`; search/list accept repeatable `--tag` plus `--tag-match any|all`; explicit-ID bulk accepts workspace but correctly omits query-only `tag_match`. Verified by CliRunner and store contract tests.
- [x] AC6: MCP exposes workspace/tag/view tools; existing store/search/list descriptions and schemas cover workspace/project compatibility and query tag matching. Remote management scopes, workspace/tag allowlists, and memory operation scopes are enforced; local stdio remains trusted. Verified by tools/list, MCP calls, and denial tests.
- [x] AC7: OAuth advertises management scopes only as opt-in and leaves default client scopes/role grants unchanged; consent explains scopes and live user/source-token grants constrain issuance. Verified by OAuth registration and password-flow tests.
- [x] AC8: Existing migration hash/resume/verify and mutation-recovery CLI contracts remain intact; focused contracts and full server pytest pass.

## Constraints & invariants

- Continue on `feat/workspace-organization` in `.kilo/worktrees/tough-report`; preserve pre-existing worktree changes and do not commit/push.
- Keep `MEMORY_ORG_API` as the rollback gate for new management commands/tools. Memory-rewriting reassignment/merge/detach requires `MEMORY_ORG_DUAL_WRITE=1` and installed organization indexes.
- Management permissions are independent of `memory:write`; do not imply write access. `workspace:manage` and `tag:manage` require `memory:read`.
- Workspace/tag restrictions, own/all memory ownership, OAuth source grants, and selected-workspace access must remain ANDed at store/service boundaries. Never grant target workspace access implicitly.
- Use resumable `organization_operations` with idempotency keys, bounded batches, lease/version handling, retries, and audit events for removals/merges. Do not implement in-process background jobs.
- Keep `project` compatibility and reject conflicting `workspace`/`project` values. `tag_match=any` remains the default; `all` means AND. `__unassigned__` is a filter/access marker, never a workspace slug or write assignment.
- Existing CLI convention: Typer commands and `_run`/`_print_json` helpers in `server/memory_mcp/cli.py`. Existing MCP convention: nested `@mcp.tool()` functions in `server/memory_mcp/server.py`, JSON-string results, `_require_identity()` and `_access_context()` for remote identity enforcement.
- Feature flag off must not expose new organization commands/tools; destructive operations must retain explicit confirmations in CLI unless a reviewed dry-run/idempotency contract makes confirmation redundant.

## References (inspected)

- Authoritative design: `.kilo/plans/1796416130082-workspace-organization-plan.md` (CLI, MCP, OAuth scope, compatibility, and safety contracts).
- Phase gate: `.kilo/plans/1796416130083-phased-task-list.md`, Phase 5.
- CLI idioms and existing migration/recovery commands: `server/memory_mcp/cli.py` (`_store`, `_run`, `store`, `search`, `list_cmd`, `migrate_organization_cmd`, `repair_cmd`).
- MCP identity/tool patterns and existing workspace/tag-match arguments: `server/memory_mcp/server.py` (`_require_identity`, `_access_context`, `memory_store`, `memory_search`, `memory_list`).
- Store boundary and safe organization semantics: `server/memory_mcp/store.py` (`store`, `search`, `update`, `list`, `bulk_edit`) and `server/memory_mcp/organization.py`.
- HTTP contracts and permission checks: `server/memory_mcp/web/app.py` organization routes; authorization policy: `server/memory_mcp/web/auth.py`; OAuth scopes and consent copy: `server/memory_mcp/web/oauth.py`; token/user scope validation: `server/memory_mcp/web/api_tokens.py` and `users.py`.
- Test conventions: `server/tests/test_cli.py`, `server/tests/test_web_api.py`, `server/tests/test_mcp_authorization.py`, and `server/tests/test_api_tokens.py`.
- Runtime versions: Python >=3.10, Typer >=0.12, MCP SDK >=2,<3 per `server/pyproject.toml`. Follow the checked-in adapters/decorators; no new third-party dependency or remote API is required.

## Task plan (each closes with behavioral evidence)

1. [x] Add organization service primitives shared by CLI/MCP for management reads/writes and safe operation continuation; verify validation, permissions, aliases, and failure retries in `test_organization_service.py`.
2. [x] Add CLI workspace/tag/view management and feature gate; verify with CliRunner against mongomock/FakeR2, including stable-key workspace removal.
3. [x] Add workspace options to CLI store/search/list/update/bulk and any/all to search/list; verify alias/conflict/query semantics and explicit-ID bulk behavior.
4. [x] Add MCP organization tools with access-aware checks; verify registered schemas, remote management-scope escalation, and scope denial.
5. [x] Clarify tool/API-guide descriptions; add opt-in OAuth management scopes and consent while confirming default scopes and role grants remain unchanged.
6. [x] Run focused contract/security tests and full pytest; `git diff --check`, `compileall`, and tracker JavaScript syntax check pass. Checklist/tracker updated.

## Resolved scope notes

- `tag_match` is a query predicate, so it applies to search/list and any future filter-selected bulk operation, not to store/update (which write tags, not query them). Store/update accept `--workspace` and registry-aware tags. This is a semantic correction to the shorthand Phase 5 checkbox.
- The CLI has no bulk command. Do not invent a new bulk-selection language for this phase; preserve `MemoryStore.bulk_edit` for current HTTP/use sites. Add no `--tag-match` to ID-explicit bulk edits.
- Migration and mutation-recovery CLI commands already exist. Preserve and behaviorally verify them rather than duplicating them.
