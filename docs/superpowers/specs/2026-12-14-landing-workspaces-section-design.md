# Landing workspaces section — design (short, approved)

**Intent:** `#workspaces` proves organization is a superpower (filter/merge/drag),
not just naming workspaces. Sample-first; production untouched.

**Design (approved 2026-12-14):**
- Eyebrow + H2 unchanged; add stat chips row (memories/workspaces totals).
- Cards become elevated demo-style cards: 16px radius, `--panel` surface,
  colored top accent / dot, grip handle, name, blurb, tabular count.
- Per-card demo actions: Open + Merge… buttons (toast feedback, no backend).
- Bottom lede becomes 3 icon bullets: filter by size, merge with aliases,
  drag memories between workspaces.
- Keep: reorder (drag + ←/→), reveal animation, reduced-motion, responsive
  collapse. Tokens: Material spacing/type/semantic colors; sample files only.
