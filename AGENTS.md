## Learned User Preferences

- For UI redesign work, only modify sample files (`sample-design.html`, `sample-design.css`, and plan docs) unless explicitly asked; keep production `index.html` and `app.js` unchanged.
- Use a sample-first workflow: build and review the `/sample` mockup before porting changes to production.
- API guide and skill-prompt content should be written for LLM clarity with step-by-step MCP and HTTP setup paths.

## Learned Workspace Facts

- UI design preview is at `/sample` (static mock with fake data); production live UI is at `/`.
- Web UI starts with `memory ui` after installing the server package (`cd server && pip install -e .`).
- Memory integrates via two paths: local MCP (`memory setup` → `memory mcp install`) or remote HTTP API with Bearer tokens.
