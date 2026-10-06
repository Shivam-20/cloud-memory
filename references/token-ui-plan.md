# Token page UI improvement plan

**Status: shipped** in production `index.html` / `app.js` (presets, live
preview, rotate/edit, pagination, secret MCP + curl snippets). The sections
below are the original plan. Token expiry *reminders* (webhook/email) remain
Phase 0 work in [`roadmap.md`](roadmap.md).

Redesign the admin **Tokens** tab (`#tab-tokens`) for clarity, full lifecycle
management, and better status signalling. Backend support already exists — this
is a front-end job.

## Baseline (pre-implementation)

- Header + **Create token** form (Name, Preset, Expires, Memory access, Allowed
  IPs) + **Issued tokens** list + a static "LLM usage" curl example.
- Each token renders **twice** (card markup *and* a hidden table).
- Row actions: Copy, Pause/Resume, Make own-only / Make all-access, Delete.

## Issues

1. **Permissions are opaque** — the Preset dropdown shows labels but not the
   scopes it grants; no custom scopes; no `admin` scope.
2. **Rotate is not exposed** — `onRotateToken` and the API exist, but no button.
3. **No edit** — can't rename, change scopes, extend expiry, or edit the IP
   allowlist after creation (`PATCH /api/tokens/{id}` supports all of it).
4. **Redundant rendering** — dual card + table markup; the table is hidden.
5. **Weak status/expiry signalling** — no countdown, no soon-to-expire warning,
   no active/paused/expired summary.
6. **Cluttered actions** — long, unclear "Make own-only / Make all-access" label.
7. **Create form** shows no preview of what it will grant; no custom expiry.
8. **Secret modal** only shows the raw token — no ready-to-paste snippets.

## Improvements

### High value (no backend change)

- **Rotate + Edit.** Add a Rotate action and an Edit modal covering name,
  scopes, expiry (+ "never"), IP allowlist, and memory access. All already
  supported by `PATCH /api/tokens/{id}` and `POST /api/tokens/{id}/rotate`.
- **Preset → live scope preview.** Render the scopes the selected preset grants
  (the API returns `presets` + `agent_presets`). Add a **Custom scopes** mode
  (checkboxes for `memory:read|write|delete`).
- **Unify the list** into one responsive component; drop the duplicate
  table/card markup and the hidden-table toggle.
- **Expiry + status**: relative countdown ("expires in 12d" / "expired 3d ago"),
  a warning chip when < 7 days, and a summary line
  ("3 active · 1 paused · 1 expired").

### Medium

- **Create-form live summary** chip strip: `read+write · own memories · 30 days`.
- **Preset cards/radios** with agent icons (Claude / Cursor / Codex / Copilot),
  with the dropdown kept for power users.
- **Memory access help**: "own = only memories this token creates"; show access
  as a static badge in the list and move the toggle into Edit.
- **Secret modal snippets**: copy-paste MCP `mcpServers` JSON + `curl`, filled
  with the real token; per-snippet Copy.

### Low

- Empty state with a CTA that focuses the Name field; skeleton loaders;
  aria-labels on action buttons; `aria-live` on the form status; clean mobile
  collapse.

## Long-list layout

The two-column grid breaks when the token list grows — the right column towers
over the short create form. Fix: bound the list and pin the form.

- **Sticky create card** (`position: sticky; top: 16px`) on wide screens so it
  stays reachable while the list scrolls.
- **Bounded list** — `max-height: min(58vh, 540px)` with internal scroll, so
  growth never stretches the page or unbalances the two columns.
- **Search + pagination footer** ("1–7 of N" with Prev/Next) so large token sets
  stay usable; on mobile the list falls back to natural flow
  (`max-height: none; overflow: visible`).

## Backend

No changes required. Everything maps to existing endpoints:
`GET /api/tokens` (with `presets`/`agent_presets`),
`POST /api/tokens`, `PATCH /api/tokens/{id}`, `POST /api/tokens/{id}/rotate`,
`/pause`, `/resume`, `DELETE /api/tokens/{id}`.

## Workflow

Sample-first (`AGENTS.md`): prototype in `sample-design.html` + `sample-design.css`
(the token page isn't in the sample yet), review at `/sample`, then port to
production `index.html` + `app.js`.

## Suggested order

1. Rotate + Edit modal
2. Preset scope preview + custom scopes
3. Expiry countdown + summary + unified list
4. Create-form summary + preset cards
5. Secret-modal snippets
6. Polish (empty state, a11y, responsive)
