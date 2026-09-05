# UI improvement plan

**Repo:** [Shivam-20/memory](https://github.com/Shivam-20/memory)  
**Date:** 2026-09-05  
**Based on:** live check of `https://llmcontext.duckdns.org` (admin session) + current `server/memory_mcp/web/static/*`

This replaces the older [ui-redesign-plan.md](ui-redesign-plan.md) as the working list. That doc assumed Dashboard, toasts, theme, markdown preview, and bulk delete did not exist. They do.

Stay on **vanilla JS + current CSS**. Do not rewrite in React.

Visual demo (mockups): [docs/ui-demo/index.html](../docs/ui-demo/index.html).

### Target screens

![Login gate — full page, no chrome behind the card](../docs/ui-demo/images/01-login-gate.jpg)

![Memories master–detail — list + document](../docs/ui-demo/images/02-memories-split.jpg)

![Phone — search, Filters, 3-item bottom nav](../docs/ui-demo/images/03-mobile-memories.jpg)

![Quiet dashboard — health + counts, no charts](../docs/ui-demo/images/04-dashboard.jpg)

---

## What already works

- Tabs: Dashboard, Configure, Memories, Tokens, Audit, Skill, Help
- Dashboard stats, health strip, recent memories, recent activity
- Memories: search (debounced), type/scope/when/agent filters, filter chips, pagination, split list + markdown preview, bulk delete, copy id/content, download `.md`, edit button
- Tokens: create with presets/expiry, list + revoke
- Audit log with actor / action / IP
- Toasts, light/dark toggle, skeletons, skip link, some ARIA on tabs/listbox
- API after login: 215 memories, search, get-by-id, stats, 4 active tokens

---

## Findings from the live UI check

### Blockers (security / first paint)

| # | Issue | Evidence |
|---|---|---|
| A1 | Login overlay starts `.hidden`. First paint is the full admin chrome. | `index.html` `#login-screen` has `hidden`; crawler saw Dashboard with no lock screen |
| A2 | `checkAuth()` fail-open. Default `AUTH.authenticated = true`. If `/api/me` errors, `hideLogin()` runs. | `app.js` `checkAuth` |
| A3 | Host is not on merged `master`. Bad login is **200 + ok:false**, session TTL is 7 days, `/docs` and `/api/guide` are public without a cookie. | Live curl 2026-09-05 |
| A4 | Help tab links `/docs`, `/openapi.json`, skill pack as if they were public. After hardening they 401 unless `MEMORY_PUBLIC_DOCS=1`. | Help panel + new `auth.public_docs_enabled()` |

Deploy A3 on the box first. A1/A2/A4 are code.

### High (correctness / XSS)

| # | Issue |
|---|---|
| B1 | Tokens error row interpolates `error` into `innerHTML` without `escapeHtml` (`loadTokens`, table path). Card path already escapes. |
| B2 | Markdown preview is “escape then light markup”. Good enough for trusted admin notes; not a real sanitizer. No image allowlist, no length cap on preview HTML. |
| B3 | Configure form (including secret field markup) stays in the DOM while logged out. Overlay-only. |
| B4 | `fetch` does not send credentials explicitly. Cookie works same-origin today; `credentials: "same-origin"` should be set so it cannot regress. |

### Medium (UX)

| # | Issue |
|---|---|
| C1 | Seven tabs on a narrow header. Mobile labels collide; Audit/Skill/Help get lost. |
| C2 | Memories toolbar is one long wrap of filters. On phone it pushes the list below the fold. |
| C3 | No URL sync. Refresh always lands on Dashboard; cannot share `/#memories?q=…` or a memory id. |
| C4 | Edit exists as a button but the flow is easy to miss (no inline dirty state, no Cmd+S). |
| C5 | Store-new is a separate form; preview updates, but type/scope validation errors from the new store rules will look like generic toasts unless mapped. |
| C6 | Empty list copy is “Search or refresh to load memories” even when the backend has 215 rows — first visit should auto-load page 1. |
| C7 | Dashboard “checking…” chip and login race: unauthenticated users still see backend-status chrome. |
| C8 | Relative timestamps have no `title` with the exact UTC time on every card (detail meta does some of this). |

### Low (a11y / polish)

| # | Issue |
|---|---|
| D1 | Tablist buttons are not wired to arrow-key tab pattern (`role=tab` present, keyboard move between tabs is click-only). |
| D2 | Login dialog is not `role="dialog"` + focus trap; focus is not moved to `#login-username`. |
| D3 | Contrast of muted text on dark theme needs a pass (WCAG AA). |
| D4 | No “signed in as” visible until after `updateAuthUI`; logout icon-only with title, easy to miss on mobile. |
| D5 | Help still documents public OpenAPI. Need a “docs require login” note. |

---

## Plan (phased)

### Phase 0 — Host (no UI code)

1. Pull merged `master` on OCI.
2. Set `MEMORY_SESSION_SECRET`, keep `MEMORY_TRUST_PROXY=1`, leave `MEMORY_PUBLIC_DOCS` unset.
3. Restart via `python -m memory_mcp.web.run`.
4. Smoke: unauth `/api/memories` and `/docs` → 401; bad login → 401; sixth fail → 429.

### Phase 1 — Auth shell (do this before visual work)

Files: `static/index.html`, `static/app.js`, `static/styles.css`

- Default login overlay **visible** when the page loads; hide only after `/api/me` says open-mode or a valid session.
- `checkAuth()` fail-closed: any `/api/me` failure → stay on login.
- `api()` always `credentials: "same-origin"`.
- Focus username on show; `role="dialog"`, `aria-modal="true"`, Escape does nothing until signed in.
- Escape all `innerHTML` error strings (B1).
- Help links to `/docs`: if last `/api/me` has `auth_enabled` and docs are gated, show “Sign in required” instead of a naked link.

Acceptance: no-JS and slow-JS first paint is the lock screen; unauth user never sees Configure fields.

### Phase 2 — Memories as the main app

- Auto-load first page on boot (fix C6).
- Hash routes: `#/`, `#/memories`, `#/memories/:id`, `#/configure`, `#/tokens`, `#/audit`, `#/skill`, `#/help`. Restore query/filters from `?q=&type=&scope=`.
- Collapse filters behind a “Filters” disclosure on viewports `< 800px`; keep chips visible.
- Card: type color, tags, relative time + `title=ISO`, overflow menu (copy id, copy md, download, edit, delete).
- Edit: reuse store form prefilled; dirty flag; confirm on tab switch.
- Map `StoreError` messages (`invalid type`, `already exists`, `memory_id`) to field-level errors.

Acceptance: refresh on a memory URL restores that memory; phone can search without a wall of `<select>`s.

### Phase 3 — Safer preview

- Keep custom renderer as the default (already escapes).
- Cap preview HTML size; strip images or render them as links only.
- Add a “View raw” toggle next to the rendered body.
- Optional later: `DOMPurify` only if we switch to a real markdown library.

### Phase 4 — Chrome and a11y

- Overflow “More” menu for Skill + Help on small screens (5 visible tabs max).
- Arrow keys on the tablist; `aria-controls` + `tabindex` roving.
- Keyboard: `/` focuses search on Memories, `n` opens store, `Esc` closes preview on mobile.
- Dark-theme contrast pass on `--muted` and chips.
- Document the shortcuts on Help.

### Phase 5 — Later (not this pass)

- Virtualize the list if a page size of 100 stutters (215 total is fine today).
- Import/export selection.
- First-run tour.
- Framework migration — explicitly out of scope.

---

## Suggested PR slices

1. `fix/ui-auth-shell` — Phase 1 only (small, testable with TestClient + a static HTML assert that login is not `.hidden` by default).
2. `feat/ui-hash-routes` — Phase 2 routing + auto-load.
3. `feat/ui-memories-toolbar` — mobile filters + card menu + store error mapping.
4. `fix/ui-preview-cap` — Phase 3.
5. `fix/ui-a11y-chrome` — Phase 4.

Do not mix host deploy with these PRs.

---

## Tests to add

- `test_login_overlay_visible_in_index_html` — `#login-screen` must not include `hidden` in the committed markup.
- Existing `test_login_wrong_password_is_401` after the host is upgraded.
- Frontend: a tiny node-less test or pytest that reads `app.js` and asserts `escapeHtml(error` in `loadTokens`, or extract `escapeHtml`/`renderMarkdown` to a module and unit-test XSS cases (`<script>`, `javascript:` links).

---

## Done when

- [ ] Host runs merged `master` (401/429/`/docs` gated)
- [ ] First paint is the login card when auth is on
- [ ] `/api/me` failure does not reveal the app
- [ ] Token error HTML is escaped
- [ ] `#/memories/:id` round-trips
- [ ] Mobile Memories toolbar is usable without scrolling past filters
- [ ] Help does not advertise public `/docs` when docs are gated

---

## UI design patterns (2026-09-05)

The right analog is a **notes client**, not a SaaS analytics dashboard.
Memory already has the bones: Primer-like tokens, split Memories view,
sticky header, mobile bottom nav. Steal from mail / notes apps
(Obsidian, Linear, GitHub). Do not copy chart-heavy admin templates.

### Wrong direction

KPI tiles, donut charts, glassmorphism, graph view, first-run mascot,
framework rewrite. This app stores markdown notes, not revenue.

### Right direction

Search stays on the left. The selected note fills the right. Filters
are secondary.

### Patterns to keep

| Pattern | Already in the UI |
|---|---|
| Design tokens | `--bg`, `--panel`, `--accent`, `--radius` on `[data-theme]` |
| Sticky app header | Blue bar + status chip |
| Tablist | 7 sections, `role="tab"` |
| Master–detail | `.mem-body` grid: list + markdown pane |
| Filter chips | Active type/scope/query as dismissible chips |
| Toast + skeleton | Mutations and list loading |
| Bottom nav (phone) | `--bottom-nav-h: 64px` |

### Patterns to add

**1. Gate, not overlay**  
Login should be a full route (`#/login`), not a `.hidden` sheet on top
of Configure. One card, no admin chrome behind it.

**2. Hash as state**  
`#/memories/:id?q=&type=` is the browser-history pattern. Refresh and
Back must restore the same note.

**3. Progressive disclosure on filters**  
Desktop: search + 2–3 filters visible. Phone: search only; “Filters”
opens a sheet. Chips stay visible so you see what is on.

**4. Command-style primary action**  
One accent button: **Store**. Everything else is ghost. `n` opens
store, `/` focuses search.

**5. Card = scan line**  
Each memory row: type badge · title · 2 tags · relative time with
`title=ISO`. Actions live in a `⋯` menu.

**6. Preview is a document**  
Rendered markdown + **Raw** toggle. No images-as-HTML. Cap height;
scroll the pane, not the page.

**7. Fewer top tabs**  
Primary: Dashboard, Memories, Configure. Overflow **More** for Tokens,
Audit, Skill, Help. On phone the bottom nav covers those three only.

**8. Fail-closed shell**  
First paint = lock screen when auth is on. Do not mount the settings
form until `/api/me` says so.

### Screen → pattern → phase

| Screen | Pattern | Phase |
|---|---|---|
| Login | Full-page gate | 1 |
| Memories | Master–detail + hash | 2 |
| Filters | Disclosure + chips | 2 |
| Preview | Document + raw | 3 |
| Tabs | Primary 3 + More | 4 |
| Keyboard | `/` `n` `Esc` | 4 |
