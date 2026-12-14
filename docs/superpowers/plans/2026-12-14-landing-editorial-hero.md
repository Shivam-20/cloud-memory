# Landing Editorial Hero Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the sample landing hero as an editorial headline + animated agent-session terminal, keeping the existing interactive demo and sections below.

**Architecture:** Static sample page only (`sample-landing.html/.css`); terminal animation is vanilla JS in the existing inline script, no build step, no new assets. Production `index.html`/`app.js` untouched.

**Tech Stack:** HTML/CSS/JS inline in sample files; served at `/sample/landing` by FastAPI static mounts.

**Spec:** `docs/superpowers/specs/2026-12-14-landing-editorial-hero-design.md`

## Global Constraints
- Material tokens only: spacing 4/8/12/16/24/32; type 12/14/16/20/28/32+; semantic `--panel/--border/--accent/--muted`; 16–20px radii; pill buttons 40px.
- One primary CTA in hero; masthead ghost-only.
- Terminal decorative: visual `aria-hidden`, sr-only summary; reduced-motion shows static final frame.
- Sample files only; production untouched.

## Review Focus
- Reduced-motion users must never see typing/looping (static frame + no timer).
- Screen readers must not announce typed chatter (sr-only summary only).
- Narrow viewport (~360px): terminal + hero must not overflow horizontally; CTAs wrap.
- Replay button must restart cleanly without duplicate timers/listeners.
- Typing loop must not leak intervals after tab hidden/section reload (clear on replay/complete).

---

### Task 1: Editorial hero + terminal markup/CSS

**Files:**
- Modify: `server/memory_mcp/web/static/sample-landing.html`
- Modify: `server/memory_mcp/web/static/sample-landing.css`

**Interfaces:**
- Consumes: existing `.lp`, `.btn`, `.users-tabs` patterns; ids `#demo`, `#access`, `#workspaces`.
- Produces: `.lp-hero--editorial`, `.lp-terminal` (tabs `[data-term-tab]`), `.lp-term-body` (lines), `#term-replay`, `.sr-only` summary.

- [ ] **Step 1: Hero markup** — eyebrow, H1, sub, CTA pair unchanged ids, proof row demoted (keep stats values).
- [ ] **Step 2: Terminal markup** — dots, three agent tabs (Claude Code/Codex/Copilot CLI), body container, replay button, sr-only transcript.
- [ ] **Step 3: CSS** — hero type clamp(40px,6vw,64px); terminal card 20px radius, mono 13px lines, tab active underline, responsive stack <720px.
- [ ] **Step 4: Check** — `curl /sample/landing` 200; grep `lp-terminal` in html+css.

### Task 2: Terminal typing animation

**Files:**
- Modify: `server/memory_mcp/web/static/sample-landing.html` (inline script)

**Interfaces:**
- Consumes: Task 1 `.lp-term-body`, `[data-term-tab]`, `#term-replay`.
- Produces: `runTerminal()` typing loop; tab switching resets script per agent; reduced-motion renders final frame instantly.

- [ ] **Step 1: Script data** — per-agent line arrays (store → search → recall) with speaker prefixes.
- [ ] **Step 2: Typing loop** — char-by-char with pauses; clear timers on tab switch/replay; pause when section offscreen (IntersectionObserver).
- [ ] **Step 3: Replay + tabs wiring** — click handlers, aria-selected management.
- [ ] **Step 4: Check** — `node --check` on extracted script; reload tab, snapshot shows terminal region.

### Task 3: Verify

- [ ] **Step 1:** Reload browser tab; snapshot hero + terminal + demo intact.
- [ ] **Step 2:** `node --check`; pytest UI contract tests.
- [ ] **Step 3:** Confirm production files untouched (`git status` shows sample only).
