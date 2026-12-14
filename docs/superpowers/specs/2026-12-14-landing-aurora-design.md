# Landing aurora wash — design (short)

**Intent:** Each landing section feels intentionally improved (motion, depth,
rhythm) around a soft animated blurry background, without hurting readability.
Sample-first; production untouched.

**Approach chosen:** A — Aurora wash. Large accent-tinted blurred blobs drift
slowly behind content; all cards/panels stay solid above. (B full-page and
C hero-only rejected: B risks contrast/cards feeling floaty; C too subtle.)

## Pieces
1. **Background layer** — fixed, `aria-hidden`: 2–3 radial blobs (accent oxide,
   secondary violet/blue tokens) at low opacity (~14–22%), heavy blur
   (80–120px), slow drift keyframes (24–36s alternate). Top-anchored wash;
   page bg remains solid `--bg`. `prefers-reduced-motion`: no animation.
2. **Scroll reveal** — sections/cards fade+rise 12px on first view
   (IntersectionObserver, `.is-revealed`), staggered via transition-delay
   per index (capped). Reduced-motion: visible immediately, no transform.
3. **Per-section polish**:
   - Hero: terminal gains subtle glow shadow; proof line unchanged.
   - Steps: connector line between cards on desktop.
   - Demo: keeps elevated panel (already); rows get hover lift.
   - Workspaces/Security ruled lists: hover background tint.
   - Access form: lifted shadow so it floats above wash.
4. **No new assets/deps.** CSS + small IO script in sample files only.

## Constraints
- Material tokens; contrast of body text unchanged (solid panels).
- Motion budget: transform/opacity only; no layout thrash.
- Sample files only (`sample-landing.html/.css`).
