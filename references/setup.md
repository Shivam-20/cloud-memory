# Setup guide

Provision the two backing stores and configure the `memory` skill. You only do
this once per machine.

## 1. MongoDB Atlas (the search index)

1. Create a free cluster at <https://www.mongodb.com/atlas> (M0 tier is fine).
2. **Database Access** → add a user; note the username + password.
3. **Network Access** → allow your IP (or `0.0.0.0/0` for testing only).
4. **Connect → Drivers** → copy the connection string. It looks like:
   ```
   mongodb+srv://USER:PASS@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority
   ```
5. Note the database name you'll use (e.g. `llm_memory`). It doesn't need to
   exist yet — the first write creates it.

> Semantic search (planned) uses Cloudflare Workers AI embeddings in the
> existing `embedding` field — M0 Atlas is enough. Atlas Vector Search is a
> later scaling option (~50k+ memories), not a v1 requirement. See
> [`semantic-search-plan.md`](semantic-search-plan.md).

## 2. Cloudflare R2 (the content store)

1. Dashboard → **R2**. Enable it if you haven't (requires a payment method on
   file for the free tier — you won't be charged below the free allowance).
2. Note your **Account ID** (right sidebar of the Cloudflare dashboard).
3. **R2 → Manage R2 API Tokens → Create API token**:
   - Permissions: **Object Read & Write**
   - Optional: scope to a specific bucket, or allow all buckets
   - Create, then copy the **Access Key ID** and **Secret Access Key** (shown
     once).
4. Either let `memory setup` create the bucket, or create one now
   (e.g. `llm-memory`).

## 3. Install the Python package

```bash
cd /path/to/skills/memory/server
pip install -e .
```

This exposes two commands: `memory` (CLI) and `memory-mcp` (MCP server).

## 4. Run the setup wizard

You have three UIs for entering credentials — pick whichever you prefer:

```bash
memory setup          # (a) terminal prompts
memory setup --gui    # (b) desktop window (tkinter): fields + Test + Save
./scripts/memctl.sh gui   # same as (b), via the management script
./scripts/memctl.sh set-creds   # (c) bash prompts → ~/.config/memory/memory.env
```

You'll be prompted for:

| Field | Source |
|---|---|
| `MONGODB_URI` | Atlas connection string |
| `MONGODB_DB` | e.g. `llm_memory` (default) |
| `MEMORY_COLLECTION` | e.g. `memories` (default) |
| `R2_ACCOUNT_ID` | Cloudflare account id |
| `R2_ACCESS_KEY_ID` | R2 API token access key |
| `R2_SECRET_ACCESS_KEY` | R2 API token secret |
| `R2_BUCKET` | e.g. `llm-memory` |
| `R2_ENDPOINT` | auto-derived; leave blank |
| `R2_PUBLIC_BASE` | leave blank for private bucket |
| `R2_PRESIGN_TTL` | seconds; default 3600 |

The wizard **live-tests both connections** before saving. If the R2 bucket is
missing it offers to create it. On success it writes backend credentials to
`~/.config/memory/creds.db` (SQLite) and non-secret settings to
`~/.config/memory/config.toml`, both with mode 0600.

The desktop GUI (`memory setup --gui`) has three tabs:

- **Credentials** — the field form with per-field validation and error highlight,
  per-row copy + show/hide for secrets, a live backend-completeness footer,
  auto-derived R2 endpoint preview, and a progress bar across `Test MongoDB / R2 / All`.
  `Enter` saves, `Ctrl+Enter` saves & tests.
- **Config** — masked view of the resolved config with buttons to copy the path,
  open the file/folder, or refresh.
- **Memories** — browse/search (debounced), filter by type/scope, preview the
  markdown body, copy id/content, and delete with confirmation.

GUI preferences (theme + window size) persist in `~/.config/memory/gui.json`
(next to config.toml and creds.db, honouring `MEMORY_CONFIG_DIR`). A dark-mode
toggle lives in the window header.

### Verify

```bash
memory setup --check        # re-run connection tests
memory config show          # see resolved config (secrets masked)
memory config path          # print the config file path
```

## Alternative: environment variables

Env vars **override** the config file — handy for CI, containers, or shared
machines. See `.env.example` for the full list. Minimal:

```bash
export MONGODB_URI="mongodb+srv://..."
export R2_ACCOUNT_ID="..."
export R2_ACCESS_KEY_ID="..."
export R2_SECRET_ACCESS_KEY="..."
export R2_BUCKET="llm-memory"
```

## Next steps

- [`r2.md`](r2.md) — bucket management, public URLs, presigning.
- [`mcp-registration.md`](mcp-registration.md) — wire the server into each LLM tool.
- [`cli.md`](cli.md) — full CLI reference.
