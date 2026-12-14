# Landing editorial hero — design (short)

**Intent:** Make the signed-out landing sell Memex in ~10 seconds: an agent-first
visitor sees a live agent session storing and recalling memory across tools,
then can try the same flows interactively. Sample-first; production untouched
until approved/ported.

**Approach chosen:** B — Editorial hero (over A polish-current and C demo-first).

## Layout (top → bottom)
1. Masthead (unchanged): brand · section nav · Get started ghost.
2. Editorial hero: eyebrow, oversized H1 (clamp 40–64px), sub, one CTA pair
   (Sign in primary / Request access ghost), quiet one-line proof row
   (replaces 4-stat strip prominence).
3. Agent-session terminal card: window chrome (dots + tabs: Claude Code /
   Codex / Copilot CLI), scripted typing loop — store decision (agent A) →
   new session (agent B) → search → recall snippet. Pauses, respects
   prefers-reduced-motion (static final frame), replay button, aria-live off
   during animation with sr-only transcript summary.
4. Interactive demo (existing): store / search / drag-move + Move-to selects.
5. Workspaces ruled list (existing, reorderable cards remain).
6. Private by design ruled list (existing).
7. Access: copy + tabbed form card (existing, tabpanel semantics kept).
8. Footer.

## Rules
- Material tokens only (spacing 4/8/12/16/24/32; type 12/14/16/20/28/32+;
  semantic --panel/--border/--accent/--muted; 16–20px radii; pill buttons 40px).
- One primary CTA in hero; masthead stays ghost-only (no duplicate pair).
- Terminal animation is decorative: `aria-hidden` visual + sr-only summary;
  no autoplay without pause under reduced-motion.
- Production `index.html`/`app.js` untouched; only `sample-landing.html/.css`.

## Non-goals
- No new backend/API. No production port in this change. No new sections
  beyond hero/terminal restructuring.

## Builder calls (mine, correctable)
- Terminal script lines are fake/demo-labeled, matching existing demo honesty.
- Hero proof row keeps real numbers (2,285 memories / 66 workspaces).
