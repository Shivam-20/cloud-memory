# UI Improvement Plan (Sample-First)

**Strategy:** Build and review an interactive mockup before touching production `index.html` / `app.js`. Approve the sample, then port changes tab-by-tab.

## Preview the sample

```bash
cd server && pip install -e .
memory ui --no-browser
# Open http://127.0.0.1:<port>/sample
```

The sample is a **static mock** with fake data. It reuses the production design system (`styles.css`) and layers proposed styles in `sample-design.css`.

| URL | Purpose |
|---|---|
| `/` | Production UI (live API) |
| `/sample` | Design preview (no API calls) |

---

## Current state vs target

### Already shipped (v1 UI)

| Area | Status |
|---|---|
| Tabs: Dashboard, Configure, Memories, Tokens, Audit, Skill, Help | Done |
| Hash routing (`#/memories/:id`) | Done |
| Setup wizard + per-backend test chips | Done |
| Memory search, filters, filter chips, pagination | Done |
| Bulk delete, inline edit, raw/rendered preview | Done |
| Store/Edit modal, related memories | Done |
| API tokens CRUD, audit log table | Done |
| Light/dark theme toggle, toast notifications | Done |
| Keyboard shortcuts (`/`, `n`, Cmd+K → search) | Done |

### Proposed improvements (sample shows these)

| # | Improvement | Sample section | Phase |
|---|---|---|---|
| 1 | **Modern bento dashboard** — hero search, KPIs, actions, infra, type chart, feed, timeline | Dashboard | A |
| 2 | **Command palette** (⌘K) — jump tabs, store memory, test connections | Global overlay | A |
| 4 | **Modern memories view** (`memv`) — split layout, rich cards, preview header, raw/rendered | Memories | A |
| 5 | **Type-accent memory cards** — colored left border per memory type | Memories list | A |
| 6 | **Density toggle** — compact vs comfortable list rows | Memories toolbar | B |
| 7 | **Skeleton loading** states for list + preview pane | Memories (demo toggle) | B |
| 8 | **Saved filter presets** — pin common searches as chips | Memories toolbar | B |
| 8 | **Resizable split pane** — drag handle between list and preview | Memories body | C |
| 9 | **Onboarding tour** — 3-step overlay for first visit | Global (demo button) | C |
| 10 | **Mobile bottom nav** — replace crowded top tabs on narrow screens | Layout | C |
| 11 | **Markdown preview polish** — better heading/code/table styles | Preview pane | B |

---

## Sample-first workflow

```
┌─────────────┐     ┌──────────────┐     ┌─────────────────┐     ┌──────────────┐
│ 1. Mockup   │ ──► │ 2. Review    │ ──► │ 3. Port CSS     │ ──► │ 4. Wire API  │
│ sample.html │     │ in browser   │     │ → styles.css    │     │ → app.js     │
└─────────────┘     └──────────────┘     └─────────────────┘     └──────────────┘
```

1. **Mockup** — edit `static/sample-design.html` + `static/sample-design.css` only.
2. **Review** — open `/sample`, toggle theme/density/command palette, click memories.
3. **Port CSS** — move approved classes from `sample-design.css` into `styles.css`.
4. **Wire API** — implement JS in `app.js`; keep sample in sync as reference.

Do **not** change production files until the sample is approved for that phase.

---

## Implementation phases

### Phase A — High-impact polish (1–2 days)

- [ ] Modern bento dashboard (`dash-*` classes from sample)
- [ ] Command palette component (`cmd-palette`)
- [ ] Type-accent borders on `.mem-card` (reuse badge color tokens)
- [ ] Port `sample-design.css` rules → `styles.css`

**Acceptance:** Dashboard shows KPIs + feed; search jumps to Memories; ⌘K opens palette; memory list has type colors.

### Phase B — UX depth (2–3 days)

- [ ] Density preference in `localStorage` (`memory.density`)
- [ ] Skeleton placeholders during `loadMemories()` / `selectMemory()`
- [ ] Saved filter presets (store `{label, q, type, scope}` in `localStorage`)
- [ ] Markdown preview typography (`.md-body` headings, code blocks, tables)

**Acceptance:** Toggle persists across reload; filters save/load; preview matches sample styling.

### Phase C — Layout & onboarding (2–3 days)

- [ ] Resizable split pane (CSS `resize` or small drag handler)
- [ ] First-visit tour (`memory.tour.done` in `localStorage`)
- [ ] Mobile bottom nav for primary tabs; overflow in “More”
- [ ] Remove or archive `sample-design.css` once fully ported

**Acceptance:** Works on 375px viewport; tour skippable; sample and production visually aligned.

---

## Files

| File | Role |
|---|---|
| `server/memory_mcp/web/static/sample-design.html` | Interactive mockup |
| `server/memory_mcp/web/static/sample-design.css` | Proposed styles (not in production yet) |
| `server/memory_mcp/web/static/styles.css` | Production design system |
| `server/memory_mcp/web/static/app.js` | Production client logic |
| `server/memory_mcp/web/app.py` | Serves `/` and `/sample` |

---

## Design tokens (unchanged)

Keep using existing CSS variables from `styles.css` (`--accent`, `--panel`, `--border`, etc.) so the sample matches the tkinter GUI palette in `gui_theme.py`.

Type badge colors (already in production):

| Type | Accent |
|---|---|
| note | blue |
| fact | green |
| decision | orange |
| task | purple |
| preference | teal |
| reference | pink |
| code | gray |
| conversation | indigo |

---

## Success metrics

| Metric | Target |
|---|---|
| Configure → first memory stored | ≤ 3 min (new user, with tour) |
| Search → preview visible | ≤ 2 clicks / 1 keyboard path |
| WCAG AA contrast | Core flows pass axe audit |
| Mobile usability | All primary actions reachable without horizontal scroll |

---

## Open questions

1. **Framework?** Stay vanilla JS — the SPA is ~2.6k lines and dependency-free; a framework adds build tooling for little gain at current size.
2. **Command palette scope?** Start with navigation + 4 actions (store, test, refresh, theme); expand later.
3. **Virtualized list?** Only if users routinely have >500 memories per page; pagination is sufficient for v1.

---

*Last updated: 2026-09-11 · Preview: `memory ui` → `/sample`*
