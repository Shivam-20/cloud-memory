"""Source contracts for the Reading Room UI redesign.

These assert the shipped static assets rather than a browser runtime; the
end-to-end check (computed styles at multiple viewports) is manual via the
/tmp/memex-preview harness, as the plan requires.
"""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "memory_mcp" / "web" / "static"


def _index() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC / "reading-room.css").read_text(encoding="utf-8")


def _app_js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def test_dashboard_heading_and_subtitle_exist() -> None:
    html = _index()
    assert '<h2 class="dash-title app-page__title">Today</h2>' in html
    assert 'id="dash-sub"' in html


def test_dashboard_today_sections_are_labelled_and_wired() -> None:
    html, js = _index(), _app_js()
    for title in ("review", "workspace", "latest", "agents", "chart", "system"):
        assert f'aria-labelledby="today-{title}-title"' in html
        assert f'id="today-{title}-title"' in html
    assert '<label class="today-picker">Workspace <select id="today-workspace"' in html
    assert "/api/today" in js
    # The full health report is far too slow to load with the dashboard.
    assert "/api/quality/conflicts" in js
    assert "/api/quality/health" not in js


def test_dashboard_quick_actions_exist() -> None:
    html = _index()
    assert 'id="store-memory-btn"' in html
    assert 'id="browse-memories-btn"' in html


def test_dashboard_css_section_exists() -> None:
    css = _css()
    assert "DASHBOARD — reading room index" in css


def test_dashboard_css_rail_and_strip_rules() -> None:
    css = _css()
    assert ".dash-rail .dash-kpi-item" in css
    assert ".dash-strip .dash-kpi-item" in css


def test_audit_css_section_exists() -> None:
    css = _css()
    assert "AUDIT — the ruled ledger" in css


def test_skill_css_section_exists() -> None:
    css = _css()
    assert "SKILL — the dossier" in css


def test_admin_only_tabs_unchanged() -> None:
    js = _app_js()
    assert "ADMIN_ONLY_TABS" in js


def test_admin_only_tabs_contains_configure() -> None:
    """Sanity: configure stays in ADMIN_ONLY_TABS."""
    js = _app_js()
    start = js.index("const ADMIN_ONLY_TABS")
    end = js.index("]", start) + 1
    block = js[start:end]
    assert '"configure"' in block


def test_tokens_form_has_scope_acl_checkbox() -> None:
    html = _index()
    assert 'id="tok-scope-acl"' in html


def test_tokens_edit_modal_has_scope_acl_checkbox() -> None:
    html = _index()
    assert 'id="tok-edit-scope-acl"' in html


def test_app_js_wires_scope_acl_create() -> None:
    js = _app_js()
    assert 'body.scope_acl = true' in js


def test_app_js_wires_scope_acl_patch_and_badge() -> None:
    js = _app_js()
    assert "scope_acl:" in js
    assert "tokv-badge--acl" in js


def test_dashboard_hero_copy_hides_stack() -> None:
    js = _app_js()
    assert "Mongo + R2 configured" not in js
    assert '">mongo ' not in js  # config chips no longer named per backend
    assert "Backends incomplete" not in js


def test_dashboard_timeline_grid_on_button() -> None:
    """The timeline grid must target the button, not the li.

    The li's only child is the whole button; a grid on the li crushes every
    row into the 42px time track (the bug this fixes).
    """
    css = _css()
    li_rule = css.index(".dash-timeline-list li {")
    block = css[li_rule : css.index("}", li_rule)]
    assert "display: grid" not in block
    item_rule = css.index(".dash-timeline-item {")
    item_block = css[item_rule : css.index("}", item_rule)]
    assert "grid-template-columns: 62px 1fr auto" in item_block


def test_infra_card_and_audit_copy_hides_stack() -> None:
    """Dashboard infra rows and the audit empty-state use neutral names."""
    js = _app_js()
    assert 'row("MongoDB Atlas"' not in js
    assert 'row("Cloudflare R2"' not in js
    assert "Audit requires MongoDB" not in js
    assert "sem.model" not in js  # embedding-model id stays out of the UI


# ── Public landing (front porch) ─────────────────────────────────────────
def _landing_section() -> str:
    html = _index()
    start = html.index('id="landing"')
    end = html.index('<main class="content"', start)
    return html[start:end]


def test_landing_section_exists() -> None:
    html = _index()
    assert 'id="landing"' in html
    assert 'id="landing-signin"' in html
    assert "Your AI tools forget." in html and "Memex remembers." in html


def test_landing_css_section_exists() -> None:
    css = _css()
    assert "LANDING — the front porch" in css
    assert "body.lp-gated header.app-header" in css


def test_app_js_landing_gating() -> None:
    js = _app_js()
    assert "function showLanding()" in js
    assert "function dismissLogin()" in js
    # The sign-in modal opens only from landing CTAs (hero, bottom CTA,
    # masthead, request window, plus definition/comments) — never automatically
    # on load, 401, or logout. Count grew with the editorial landing port.
    assert js.count("showLogin()") == 6
    assert "checkAuth" in js and "showLanding();" in js
    assert '$("#landing-signin")?.addEventListener("click", () => showLogin());' in js
    assert '$("#login-dismiss")?.addEventListener("click", () => dismissLogin());' in js


def test_landing_copy_no_stack_names() -> None:
    section = _landing_section()
    for stack in ("MongoDB", "Mongo", "Cloudflare R2", "R2"):
        assert stack not in section


def test_landing_hidden_by_default_and_gate_class() -> None:
    html = _index()
    assert 'id="landing" class="lp hidden"' in html
    assert 'class="login hidden"' in html  # modal starts closed; CTA opens it


def test_route_guard_and_logout_land_on_porch() -> None:
    """routeFromHash ignores hashes while signed out; logout reloads a clean shell."""
    js = _app_js()
    start = js.index("function routeFromHash")
    assert "if (!AUTH.authenticated) return;" in js[start:start + 140]

    onl_start = js.index("async function onLogout")
    onl = js[onl_start:js.index("\n}\n", onl_start)]
    assert "showLanding();" in onl
    # Private data must not linger in the DOM after sign-out.
    assert "location.reload()" in onl


def test_dismiss_login_returns_focus_to_landing_cta() -> None:
    js = _app_js()
    start = js.index("function dismissLogin")
    block = js[start:js.index("\n}\n", start)]
    assert '$("#landing-signin")?.focus();' in block


def test_landing_anchor_hashes_pruned_on_login() -> None:
    js = _app_js()
    start = js.index("function hideLanding")
    block = js[start:js.index("}", start) + 1]
    assert "/^#lp-/" in block and "history.replaceState" in block


# ── Access register (people + keys + requests) ───────────────────────────
def test_people_and_tokens_views_are_separate() -> None:
    html = _index()
    assert 'id="users-view-people"' in html
    assert 'id="users-view-tokens"' in html
    assert 'id="arv-people-body"' in html
    assert 'id="tok-list-count"' in html
    assert 'id="requests-panel"' not in html
    assert 'id="landing-signup"' in html


def test_access_register_css_section_exists() -> None:
    css = _css()
    assert "ACCESS REGISTER — people + keys + requests" in css
    assert ".arv-card" in css and ".arv-scrim" in css
    assert ".tokv-grid--solo" in css


def test_access_register_js_contracts() -> None:
    js = _app_js()
    assert "function renderRegister()" in js
    assert "function loadRegister()" in js
    assert "function openConfirmModal(" in js
    assert "function openPersonModal(" in js
    assert "function onResetUserPassword(" in js
    assert "function onSignupSubmit(" in js
    # Full treatment: the register + token-delete flows use the in-app confirm
    # modal, never browser confirm() (legacy panels outside this scope excepted).
    del_user = js[js.index("async function onDeleteUser("):js.index("function onRegisterPanelClick")]
    disable_user = js[
        js.index("async function onSetUserDisabled("):js.index("async function onDeleteUser(")
    ]
    del_token = js[js.index("async function onDeleteToken("):js.index("// ── Audit log tab")]
    for block in (del_user, disable_user, del_token):
        assert "confirm(" not in block
        assert "openConfirmModal(" in block
    # The scope-ACL marker survives in register key rows.
    assert "tokv-badge--acl" in js


def test_register_modals_exist() -> None:
    html = _index()
    for mid in ("arv-confirm", "arv-person", "arv-reset", "arv-cred", "arv-signup"):
        assert f'id="{mid}"' in html


def test_org_library_is_memories_local_not_app_menu() -> None:
    html = _index()
    # Integrated release (local master): library is #mem-library inside the
    # Memories panel; workspace selectors use *-org-context ids. The origin
    # branch's org-library/org-*-workspace naming was superseded by the merge.
    assert 'id="mem-library"' in html
    assert 'id="mem-org-context-select"' in html
    assert 'id="dash-org-context"' in html
    assert 'id="graph-org-context"' in html
    assert 'id="store-org-workspace"' in html
    assert 'id="mem-org-bulkbar"' in html
    assert 'id="tok-org-access"' in html
    assert 'value="workspace:manage"' in html
    lib_at = html.index('id="mem-library"')
    memories_at = html.index('id="tab-memories"')
    menu_at = html.find('id="app-menu"')
    assert memories_at < lib_at
    assert menu_at == -1 or lib_at != menu_at
    css = _css()
    assert "#tab-memories .mem-library" in css
    assert "data-memory-org-ui" in html
    js = _app_js()
    assert "await loadOrganizationUI();" in js
    assert 'id === "app-menu"' not in js


def test_home_page_story_is_wired_and_honest() -> None:
    section, js = _landing_section(), _app_js()
    for name in ("landing-signin", "landing-signin-2", "landing-signup", "landing-signup-2", "landing-getstarted"):
        assert section.count(f'id="{name}"') == 1
        assert f'$("#{name}")' in js
    for anchor in ("lp-flow", "lp-workspaces", "lp-private"):
        assert f'href="#{anchor}"' in section and f'id="{anchor}"' in section
    # Searches are not audited, so the page must not claim they are.
    assert "every store, search" not in section.lower()
    # Screen-reader-only text needs its hiding rule on the live page.
    assert ".sr-only {" in (STATIC / "top-navigation.css").read_text(encoding="utf-8")


def test_sign_in_window_matches_the_home_page() -> None:
    html, js = _index(), _app_js()
    window = html.split('id="login-screen"', 1)[1].split("<!-- Access register modals -->", 1)[0]
    assert "Sign in to Memex" in window
    for old in ("Agent Memory", "HttpOnly", "register"):
        assert old not in window
    assert 'id="login-token" type="password"' in window  # never show the secret
    assert 'id="login-error" class="signin-error hidden" role="alert"' in window
    assert "Wrong username or password." in js


def test_request_access_window_matches_sign_in() -> None:
    html, js = _index(), _app_js()
    window = html.split('id="arv-signup"', 1)[1].split('id="org-dialog"', 1)[0]
    assert 'class="signin"' in window and 'minlength="8"' in window
    assert "register" not in window
    flow = js[js.index("function openSignupModal"):js.index("async function onCreateToken")]
    assert "access register" not in flow


def test_public_windows_are_wired_before_sign_in() -> None:
    """boot() only runs once signed in; visitors need these bound in init()."""
    js = _app_js()
    init = js[js.index("async function init() {"):js.index("async function boot() {")]
    before_auth = init[:init.index("await checkAuth()")]
    for binding in ('$("#landing-signup")', '$("#landing-signup-2")', '$("#landing-signin")',
                    '$("#arv-signup-form")', '$("#arv-signup-signin")', '$$(".arv-close")', '$("#login-form")'):
        assert binding in before_auth, binding
