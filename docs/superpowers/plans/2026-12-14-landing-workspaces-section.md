# Landing Workspaces Section Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild `#workspaces` as elevated cards with demo Open/Merge actions, stat chips, and icon-bullet features.

**Architecture:** Static markup/CSS in `sample-landing.html/.css` + tiny demo toast handlers in the existing inline script. No new files.

**Tech Stack:** Vanilla HTML/CSS/JS, Material tokens.

**Spec:** `docs/superpowers/specs/2026-12-14-landing-workspaces-section-design.md`

## Global Constraints
- Sample files only; production untouched.
- Material tokens; transform/opacity motion; reduced-motion respected.

## Review Focus
- Reorder (drag/keys) must keep working after card restyle.
- Demo buttons must not navigate/submit anything.
- Narrow viewport: cards stack, actions wrap, no horizontal overflow.

---

### Task 1: Cards + actions + bullets
**Files:** Modify `sample-landing.html`, `sample-landing.css`
- [ ] Stat chips row under H2.
- [ ] Elevated card CSS (surface, radius, accent top border via dot row, hover lift).
- [ ] Open/Merge demo buttons per card + toast handlers.
- [ ] Bottom lede -> 3 icon bullets.
- [ ] Check: reload tab snapshot; node --check; pytest UI tests; git status sample-only.
