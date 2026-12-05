# CLI reference

The `memory` command mirrors the MCP tools for manual / scripted use. Output is
a rich table by default for listings; pass `--json` (or `--no-table`) for raw JSON.
Setup/config commands are CLI-only.

## Global

```
memory [--help] [--version] <command> [options]
```

Common conventions: repeatable flags like `--tag` accept multiple values;
datetimes are ISO-8601. Exit codes: 0 ok, 1 store/config error, 2 not found.

## setup — interactive credential wizard

```
memory setup [--check] [--non-interactive] [--force] [--gui]
```

- (default) prompts for Mongo + R2 in the terminal, tests both, saves `~/.config/memory/config.toml` + `~/.config/memory/creds.db`
- `--check` — only test the current config (no prompts)
- `--non-interactive` — read env/flags only; error if incomplete (CI)
- `--force` — overwrite an existing config file
- `--gui` — open a **desktop window** (tkinter) with labeled fields for all
  settings, separate **Test MongoDB** / **Test R2** / **Test All** buttons
  (real pymongo + boto3 checks in a background thread; each shows a colored
  ✓/✗ next to it), plus **Save** and **Save & Test All**. Requires tkinter
  (Python stdlib; on Debian/Ubuntu Linux run `sudo apt install python3-tk`).
  The equivalent via the management script: `./scripts/memctl.sh gui`

## config

```
memory config show     # resolved values, secrets masked
memory config path     # print the config file path
```

## store

```
memory store --content <md> [--title T] [--type T] [--tag T]... [--scope S]
             [--project P] [--agent A] [--source S] [--metadata JSON]
```

`-c`/`--content`, `-t`/`--title`. `--metadata` takes a JSON object string.

## search

```
memory search [QUERY] [--mode hybrid|semantic|keyword]
              [--tag T]... [--scope S] [--project P] [--type T]
              [--limit N] [--table|--json]
```

Empty `QUERY` returns recent items (match-all). Default `--mode hybrid`.
Use `--mode semantic` for meaning (Workers AI embeddings). Default output is a table.

## get

```
memory get <id> [--metadata-only]
```

Prints the full memory (metadata + content from R2). `--metadata-only` skips
the R2 fetch.

## download

```
memory download <id> [--url] [--out FILE]
```

- default: prints the `.md` body to stdout
- `--out FILE`: write the `.md` to a file
- `--url`: instead print a presigned URL (and `public_url` if configured)

## update

```
memory update <id> [--content MD] [--title T] [--type T] [--tag T]...
              [--scope S] [--project P] [--agent A] [--source S] [--metadata JSON]
```

Only provided options change. `--tag` **replaces** the tag list (use
`--tag a --tag b` to set multiple).

## delete

```
memory delete <id> [--yes|-y]
```

Removes from Mongo first, then R2. Prompts unless `--yes`.

## list

```
memory list [--tag T]... [--scope S] [--project P] [--type T]
            [--limit N] [--table|--json]
```

Newest first. No full-text search — use `search` for that.

## stats

```
memory stats
```

Counts by type / scope / project.

## Organization migration (operator-only)

Organization migration is a Mongo-only backfill. It does not rewrite R2 Markdown.
Take an export/backup first, review the complete dry-run report and any collision
or unresolved-memory mapping, and only apply the exact reviewed plan hash.

```bash
# Read-only analysis; save/edit mapping_template if it reports unresolved rows.
memory migrate-organization --dry-run

# After reviewing the report, optionally pass the edited JSON mapping template.
memory migrate-organization --dry-run --mapping organization-mapping.json

# Apply a reviewed plan in bounded batches; copy the returned job_id to resume.
memory migrate-organization --apply --plan-hash <sha256> --mapping organization-mapping.json
memory migrate-organization --resume <job_id> --batch-size 100
memory migrate-organization --verify <job_id>
```

Set `MEMORY_ORG_DUAL_WRITE=1` before allowing writes during/after the migration.
New stores and explicit project/tag edits write canonical slugs to Mongo and
frontmatter; content-only edits preserve legacy raw project/tag spellings. The
migration CAS-checks the raw fields, retains a resumable worklist, and writes
per-memory failures to `schema_migration_errors`. Do not enable canonical reads
until verification reports `ready: true` and shadow workspace/tag/ACL mismatch
counts are zero.

Mapping JSON accepts `projects` and `tags` objects mapping each raw value to a
canonical slug, and `memory_projects` mapping project-scoped memories without a
project to an explicit workspace slug. Example:

```json
{"projects": {"Old Name": "new-name"}, "tags": {}, "memory_projects": {"memory-id": "new-name"}}
```

## Examples

```bash
# Store
memory store -c "Pick Postgres 16 for the main DB." --type decision \
  --tag db --tag backend --scope project --project myapp --agent claude

# Recall
memory search "database choice"
memory search "what DB did we pick" --mode semantic
memory search "" --tag db --table

# Export
memory download abc123de --out decision.md
memory download abc123de --url

# Maintain
memory update abc123de -c "Updated: Postgres 16 + PgBouncer." --tag db
memory delete abc123de -y
memory stats
```

## Running without install

The skill ships a shim that runs the CLI from source:

```bash
python /path/to/skills/memory/scripts/memory.py search "foo"
```

This adds `server/` to `sys.path` if the package isn't pip-installed.
