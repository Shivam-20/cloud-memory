"""Source-contract checks for the default-off workspace organization UI."""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "memory_mcp" / "web" / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_organization_shell_is_scoped_to_memories_and_server_flag() -> None:
    html = _read("index.html")
    assert 'data-memory-org-ui="__MEMORY_ORG_UI__"' in html
    memories = html.index('id="tab-memories"')
    library = html.index('id="mem-library"')
    next_panel = html.index('id="tab-tokens"')
    assert memories < library < next_panel
    # Outside #mem-chrome: it is locked separately while a memory is open.
    assert library < html.index('id="mem-chrome"')


def test_active_memories_org_layout_overrides_legacy_flex_only_when_enabled() -> None:
    css = _read("reading-room.css")
    legacy = _read("styles.css")
    assert "body.tab-memories #tab-memories.panel--active {" in legacy
    rule = "body.tab-memories #tab-memories.panel--active.is-org-ui {"
    assert rule in css
    desktop = css[css.index(rule):css.index("}", css.index(rule))]
    assert "display: grid" in desktop
    assert "grid-template-columns: minmax(210px, 244px) minmax(0, 1fr)" in desktop
    mobile = css[css.index("@media (max-width: 900px)", css.index(rule)):]
    assert rule in mobile and "grid-template-columns: minmax(0, 1fr)" in mobile


def test_org_bootstrap_is_explicit_and_flag_gated() -> None:
    js = _read("app.js")
    assert 'document.body?.dataset?.memoryOrgUi === "1"' in js
    assert 'api("/api/organization")' in js
    assert "if (!organizationUI.enabled) return;" in js
    assert "renderOrganizationLibrary();" in js
    assert 'Loading organization data…' in js
    assert 'if (!organizationUI.enabled || !organizationUI.loaded || organizationUI.error) return false;' in js
    assert '$("#mem-org-retry")?.addEventListener("click", loadOrganizationUI)' in js


def test_org_route_actions_use_canonical_memory_route_state() -> None:
    js = _read("app.js")
    assert "RouteState.normalize" in js
    assert "RouteState.contextKey" in js
    assert "syncMemRoute" in js
    assert 'memRouteOnly.view' in js
    assert '$("#mem-org-view-create")?.addEventListener("click", () => openOrganizationViewDialog())' in js
    assert 'mem-org-tag-match' in _read("index.html")


def test_workspace_removal_requires_dry_run_before_confirmation() -> None:
    js = _read("app.js")
    start = js.index("function organizationRemovalStorageKey")
    end = js.index("function openOrganizationBulkDialog", start)
    flow = js[start:end]
    assert 'dry_run: true' in flow
    assert 'dry_run: false' in flow
    assert "idempotency_key" in flow
    assert "sessionStorage.setItem" in flow
    assert 'Retry failed item' in flow
    assert 'removal.action = $("#org-remove-action").value' in flow
    assert 'removal.action === "reassign"' in flow
    assert 'dry_run: false' in flow


def test_bulk_organization_controls_have_retry_and_partial_status() -> None:
    html = _read("index.html")
    js = _read("app.js")
    assert 'id="mem-org-bulk-retry"' in html
    assert 'id="mem-org-bulk-status"' in html
    assert "organizationUI.failedBulk" in js
    assert 'const endpoint = isArchive ? `/api/memories/bulk-${action}` : "/api/memories/bulk-edit"' in js
    assert 'body.unassign_workspace = true' in js


def test_user_and_token_workspace_access_include_unassigned_and_preview() -> None:
    html = _read("index.html")
    js = _read("app.js")
    assert 'id="tok-allowed-workspaces" multiple' in html
    assert 'id="tok-edit-allowed-workspaces" multiple' in html
    assert 'id="user-create-workspaces" multiple' in html
    assert 'id="arv-person-workspaces" multiple' in html
    assert '"__unassigned__", "Unassigned"' in js
    assert 'selected mode with no workspaces' in js
    assert "workspace_access" in js and "allowed_workspaces" in js


def test_org_controls_expose_accessible_dialog_sheet_and_status_contracts() -> None:
    html = _read("index.html")
    css = _read("reading-room.css")
    js = _read("app.js")
    assert 'aria-label="Close memory library"' in html
    assert 'aria-live="polite"' in html
    assert 'id="mem-org-retry" hidden' in html
    assert '<dialog class="mem-org-dialog"' in html
    assert ".mem-org-dialog :focus-visible" in css
    assert 'event.key === "Escape"' in js
    assert '$("#mem-library-close")?.focus()' in js


def test_new_token_workspace_choice_is_not_hidden_in_more_limits() -> None:
    """New tokens default to no workspaces, so the choice must stay visible."""
    form = _read("index.html").split('<form id="tok-form"', 1)[1].split("</form>", 1)[0]
    assert form.index('id="tok-org-access"') < form.index("<details>")
    assert form.index('id="tok-workspace-preview"') < form.index("<details>")


def test_rebuilt_list_keeps_workspace_drag_and_bulk_actions() -> None:
    js = _read("app.js")
    row = js[js.index("function memoryRowEl("):js.index("function memoryDayLabel(")]
    assert "application/x-memory-ids" in row
    bar = _read("index.html").split('id="mem-bulk-bar"', 1)[1].split("mem-scrim", 1)[0]
    for action in ("move", "tags", "archive", "unarchive", "retry"):
        assert f'id="mem-org-bulk-{action}"' in bar
