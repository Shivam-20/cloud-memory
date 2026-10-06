## Learned User Preferences

- For UI redesign work, only modify sample files (`sample-design.html`, `sample-design.css`, and plan docs) unless explicitly asked; keep production `index.html` and `app.js` unchanged.
- Use a sample-first workflow: build and review the `/sample` mockup before porting changes to production.
- API guide and skill-prompt content should be written for LLM clarity with step-by-step MCP and HTTP setup paths.

## Learned Workspace Facts

- UI design preview is at `/sample` (static mock with fake data); production live UI is at `/`.
- Web UI starts with `memory ui` after installing the server package (`cd server && pip install -e .`).
- Memory integrates via two paths: local MCP (`memory setup` → `memory mcp install`) or remote HTTP API with Bearer tokens.
- Deploy target is OCI: `ubuntu@161.118.181.5` → `/opt/memory`, unit `memory-ui.service`, public `https://llmcontext.duckdns.org`. Deploy with `./scripts/deploy-oci.sh sync` (or `push`); guide in `references/deploy-oci.md`.

## Memory model

- A memory = Mongo index doc + R2 `.md` object. Doc fields: `title`, `type`, `tags`, `scope`, `project`, `agent`, `source`, `owner`, `created_at`, `updated_at`, `expires_at`, plus index-only `archived_at`.
- Lifecycle: **active** (default) / **archived** (soft-delete; content kept) / deleted (hard). List with `GET /api/memories?status=active|archived|all`; `POST /api/memories/{id}/archive` and `/unarchive`; bulk `bulk-archive` / `bulk-unarchive`; `POST /api/memories/purge-archived` permanently deletes archived. CLI: `memory archive|unarchive|purge`, `memory list --archived`. Archive is Mongo-only and never rewrites R2.

## API tokens & memory scoping

- Tokens carry `scopes` (`memory:read|write|delete`, `admin`) **and** `memory_access` (`own` | `all`), which are independent.
- `memory_access` **defaults to `own`**: an own token sees only memories it created (`owner == token_id`). `all` sees everything. Owner filtering applies to list/search/stats/get and is enforced on archive/update/delete/purge (violations → HTTP 403).
- Admins choose `memory_access` at creation (UI "Memory access" selector or the `memory_access` body field) and can flip existing tokens with the per-token "Make own-only / Make all-access" button (or `PATCH /api/tokens/{id}`).
- Memories created before ownership was introduced have `owner = null` and are invisible to own tokens.
- `/api/schema` is readable by any token with `memory:read`.

## Web UI auth

- Two session kinds: **admin** (password cookie) and **token** (Bearer kept in `localStorage`, "Sign in with an API token instead"). The server prefers Bearer over the cookie, so password login clears any stored token.
- Admin-cookie-only routes: `/api/config`, `/api/tokens`, `/api/audit`, `/api/test`, `/api/derive-endpoint`. The Configure/Tokens/Audit tabs are hidden and blocked for token sessions.
