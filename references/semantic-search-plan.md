# Semantic search with Cloudflare Workers AI — implementation plan

Add vector (semantic) recall to the memory skill, using **Cloudflare Workers AI**
for embeddings and **in-app cosine** for ranking. No Atlas M10+ upgrade, no new
vendor (Cloudflare is already used for R2).

## Goal

`memory search` / `GET /api/memories?q=…` should find memories by *meaning*,
not just keyword overlap — while keeping the existing `$text` search and adding a
hybrid ranking. Vectors never leave the server.

## Design decisions

| Decision | Choice | Why |
|---|---|---|
| Embedding provider | **Cloudflare Workers AI** | Same account as R2; free daily allocation; one vendor |
| Model | **`@cf/baai/bge-base-en-v1.5`** | Good quality, **768-dim**, cheap |
| Dimension | **768** (locked) | Recorded per doc; changing later = full re-embed |
| Vector store | **Mongo, existing `embedding` field** | No Atlas Vector Search (needs M10+/paid); tiny at current scale |
| Ranking | **in-app cosine + `$text` hybrid** | Recall + keyword precision; regex stays as last resort |
| Fallback | **text/regex when embeddings unavailable** | Never mix embedding models in one index |

Alternatives considered: Gemini `gemini-embedding-001` (max quality, up to 3072d,
second vendor); Ollama local (`nomic-embed-text`, 768d — good for offline dev, but
a *different vector space*, so do **not** mix it into the same index).

## Architecture / data flow

```
store()/update()  ──►  embed(title + "\n" + content)  ──►  doc.embedding = [768 floats]
                                                             doc.embedding_model / embedding_at
search(q)         ──►  embed(q) ─┐
                  ──►  $text(q)  ─┴─►  merge (weighted / RRF)  ──►  ranked previews
```

Store embedding **best-effort**: if the provider errors, leave `embedding=None`
and continue (the write must not fail); search then uses text only.

## Prerequisites

- A **Cloudflare API token with Workers AI permission** (`Account → Workers AI →
  Read`). R2's S3 keys do **not** work for Workers AI — it's a different API.
- The account id (already have it for R2).
- Outbound HTTPS to `api.cloudflare.com`.

## Config (`config.toml` / creds)

New non-secret settings (default off → fully backward compatible):

```
embedding_provider = "none"          # none | cloudflare
embedding_model    = "@cf/baai/bge-base-en-v1.5"
embedding_dims     = 768
cf_account_id      = "<account id>"  # may reuse the R2 account id
```

New credential (in `creds.db`, never in the repo):

```
CF_API_TOKEN = "<token with Workers AI:Read>"
```

`embedding_provider="none"` keeps semantic search disabled — the index still
works with `$text`/regex exactly as today.

## Components

### 1. Embedding client (`memory_mcp/embeddings.py`, new)

- `class Embedder` with `embed(texts: list[str]) -> list[list[float]]`.
- `CloudflareEmbedder`: `POST https://api.cloudflare.com/client/v4/accounts/{id}/ai/run/{model}`
  with `{"text": [...]}` (batch ≤ 100) and `Authorization: Bearer <token>`;
  response `result.data` → vectors.
- `NullEmbedder` for `provider="none"` (returns `None`).
- `get_embedder(cfg)` factory; validate `len(vector) == embedding_dims`.
- Only stdlib + `httpx` (already a dep) — no new heavy packages.

### 2. Store integration (`store.py`)

- `store()` and `update()`: after building content, call `embedder.embed([title+content])`,
  set `doc["embedding"]`, `doc["embedding_model"]`, `doc["embedding_at"]`. Best-effort.
- New `_embedding_doc_profile()` fields added to `schema.build_index_doc`.
- `public_view` already skips `embedding` → vectors never returned. Keep it.

### 3. Backfill CLI

- `memory embed-backfill [--batch 50] [--force] [--limit N]`.
- Iterate docs where `embedding` is missing or `embedding_model` != current
  (or `--force`), batch-embed, `$set` the vector + model + timestamp.
- Idempotent; prints progress + counts.

### 4. Hybrid search (`store.py`)

- `search(query, mode="hybrid"|"semantic"|"keyword", ...)`.
- `keyword`: current behaviour (`$text` → regex fallback).
- `semantic`: embed query, fetch candidate docs (matching the same filters,
  `embedding != null`), cosine-rank, return top-N.
- `hybrid`: run both, merge by weighted score or Reciprocal Rank Fusion; stable
  ordering; keep `score` in the result for debugging.
- Filters (type/scope/agent/owner/status) apply to both paths.
- If provider is `none` or the query embed fails → silently use keyword.

### 5. API / MCP / CLI surface

- `GET /api/memories?q=…&mode=hybrid|semantic|keyword` (default `hybrid`).
  Response shape unchanged (`rows[]` with `score`), so the UI keeps working.
- MCP `memory_search(..., mode="hybrid")`.
- CLI `memory search "…" --mode semantic`.
- Optional: a small "Search mode" selector in the Memories tab (default hybrid).

## Data model

Added index-only fields (not in the `.md` frontmatter):

- `embedding: list[float] | null` — already reserved.
- `embedding_model: str | null`
- `embedding_at: datetime | null`

## Tests

- `Embedder` with a mocked HTTP layer (no network): batching, dims validation, error → `None`.
- Store: embedding written on store/update; write succeeds when embedder fails.
- Backfill: fills only missing/outdated, idempotent, respects `--limit`.
- Search: with a fake embedder returning known vectors, cosine ranks the
  semantically-closest doc first; hybrid merges keyword + vector; falls back to
  keyword when embeddings are absent.
- `public_view` still omits `embedding`.

## Rollout

1. Ship with `embedding_provider="none"` (no behaviour change).
2. Set the token + provider on the host; run `memory embed-backfill`.
3. Flip the default search `mode` to `hybrid`; verify on `/sample`/Memories tab.
4. Keep keyword as the automatic fallback the whole time.

## Cost / limits

- Workers AI free daily allocation easily covers ~433 docs + one embed per
  store/update. No Mongo/Atlas upgrade required.
- Batch backfill ≤ 100 texts/request; add light retry/backoff.

## Scaling path (later)

At ~50k+ memories, brute-force cosine gets slow. Swap the store layer for
**Cloudflare Vectorize** or **Atlas Vector Search (M10+)** — the `embedding`
field and pipeline stay the same; only the query path changes.

## Out of scope

- Chunking long documents (memories are short, single-vector each).
- Re-ranking with a cross-encoder.
- Multi-vector / per-field embeddings.
- Migrating off Cloudflare.
