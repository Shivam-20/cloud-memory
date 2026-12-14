# Landing Aurora Wash Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an animated blurry aurora background + scroll reveals + per-section polish to the sample landing.

**Architecture:** Pure CSS background layer (fixed blobs) + IntersectionObserver reveal classes in the existing inline script. No new files/assets.

**Tech Stack:** Vanilla CSS/JS in `server/memory_mcp/web/static/sample-landing.{html,css}`.

**Spec:** `docs/superpowers/specs/2026-12-14-landing-aurora-design.md`

## Global Constraints
- Material tokens; solid `--panel` cards above wash; transform/opacity motion only.
- `prefers-reduced-motion`: blobs static, reveals instant.

## Review Focus
- Blobs must never sit above interactive content (z-index -1, pointer-events none).
- Reveal must not leave content hidden if JS fails (progressive: hidden state only via `.js-reveal` added by script).
- Reduced-motion: no drift, no rise, no blink extras beyond existing caret rule.
- Mobile: blobs stay cheap (blur radius capped; transform-only animation).

---

### Task 1: Aurora layer + reveal system
**Files:** Modify `sample-landing.html`, `sample-landing.css`
- [ ] BG markup: `.lp-aurora` with 3 blob spans, aria-hidden, before masthead.
- [ ] CSS: fixed inset-0, blur via radial-gradient + filter blur(90px), drift keyframes 28s alternate; reduced-motion off.
- [ ] JS: IO adds `.is-revealed` to `[data-reveal]`; CSS initial state only under `html.js-reveal` (script adds class first).
- [ ] Check: reload, snapshot shows aurora + sections; reduced-motion static.

### Task 2: Per-section polish
**Files:** Modify `sample-landing.css`
- [ ] Steps connector line (desktop), demo row hover lift, ws/sec hover tint, access form shadow, terminal glow.
- [ ] Check: `node --check` script; visual snapshot; git status sample-only.
