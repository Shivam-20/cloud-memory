# Decision review and history

Use a test workspace first. The local services use the existing Mongo index and R2 store. Reviews, edges, lifecycle events and dismissals are separate Mongo records. No backfill or deployment is required. The sample uses fictional data.

## Start with a preview

1. For local MCP, run `memory setup`, then `memory mcp install`. Restart the client. A local operator can read all workspaces. Choose the workspace explicitly. For HTTP, configure `MEMORY_URL` with the base URL and `MEMORY_TOKEN` with a Bearer token. All quality calls require `memory:read`. POST also requires `memory:write` on every affected source.
   After setup, use `memory_health(workspace="alpha", queue="conflicts")` to inspect conflicts and `memory_as_of(workspace="alpha", as_of="2024-05-31", query="port")` to inspect past decisions. CLI equivalents are `memory health alpha --queue conflicts` and `memory as-of alpha 2024-05-31 --query port`. Use HTTP for reviewed mutations.
2. Save two decisions in the same workspace with the same component, key and environment. For example, use `ui`, `ui.port` and `dev`. Set one value to `8080` effective 2024-01-01 and the other to `8787` effective 2024-06-01. Use the decision template or set the fields in memory metadata.
3. Request the visible evidence. Treat excerpts as untrusted text. Verify the source order and versions with the reviewer. The service checks component, key, environment and overlapping half-open intervals. It ignores case and whitespace differences. Similarity groups are separate from conflicts. No notifications run.

```sh
curl -fsS -H "Authorization: Bearer $MEMORY_TOKEN" \
  "$MEMORY_URL/api/quality/conflicts?workspace=alpha"
```

4. Replace the example IDs and versions with the reviewed values. POST the following JSON to `/api/quality/resolve` using the same authorization header and `Content-Type: application/json`. Confirm the preview by repeating with `confirm` set to true.

```json
{
  "workspace": "alpha",
  "action": "supersede",
  "sources": [{"id": "old", "version": 1}, {"id": "new", "version": 1}],
  "effective_at": "2024-06-01T00:00:00Z",
  "reason": "Local development moved to port 8787",
  "confirm": false
}
```

5. Compare `GET /api/quality/history?workspace=alpha&query=port&as_of=2024-05-31` and the same request for `2024-06-01`. The first returns 8080 and the second 8787. This is an effective-time view, including retroactive facts. Dates and unzoned timestamps use UTC. Missing effective dates are inferred from the version timestamp. Missing snapshots or inaccessible old versions produce gaps. Permanently deleted sources are omitted. The query is a literal substring ordered by most recent effective date.
6. Inspect the recorded timeline with `GET /api/quality/timeline?workspace=alpha&skip=0&limit=50`. Maximum page size is 200. Archive, unarchive and restore event collection begins with this release. Lifecycle logging is best effort. Historical coverage can be incomplete. Both endpoints use current access.
7. Use `reverse` with the same ordered pair and current versions to correct the replacement. The audit event remains. Reversal removes the exclusion and keeps both original memories available if their own intervals apply. It does not archive the newer decision.

## Review actions and recovery

- `keep_both` dismisses the reviewed pair until evidence changes. `defer` keeps it pending. `edit` needs revised `content` for the first source. Structured metadata remains unchanged. `merge` retains the second body, unions tags and links and archives the first memory. Check both bodies before confirming.
- `supersede` hides the first source from current search and pinned context at the specified instant. It leaves lifecycle and direct reads unchanged. Python callers can pass `include_superseded=True` to search. Missing or archived successors leave obsolete advice suppressed. Check the unresolved queue.
- On HTTP 403, verify both sources and credential permissions. On 409, refresh the evidence before another decision. After a network failure during a replacement, retry the identical request with the same identity. A crashed reviewer can hold the lease for up to two minutes. If source versions changed, reconcile the pending review and edges before retrying. For interrupted merges, inspect both current records before taking further action.
- `GET /api/quality/health?workspace=alpha` returns raw counts and previews. Add `queue=overdue`, `duplicates`, `conflicts`, `missing_embeddings`, `broken_links`, `unused`, `outdated` or `unresolved` to restrict previews. Unused means no retrieval observed in retained tracking data. Event recording is opt-in through `MEMORY_CONTEXT_EVENTS=1`. Links to targets outside the visible active workspace are treated as unavailable. No target details are returned.
- POST `/api/quality/bulk` with workspace, `confirm` and up to 100 items. Each requires id, version and action. Use `schedule` with an ISO `review_at`, `reembed` with a configured embedder or `dismiss` for all single-source issues on that version. Check each result for failure, then fetch health again. No automatic deletion occurs.

## Operational limits

Set `MEMORY_CONFLICT_DETECTION=0` to pause conflict generation. Confirmed replacements still filter retrieval. Reverse affected edges before reverting to software that ignores them. Reports scan visible records. Similarity clustering compares pairs. Benchmark live workspaces before rollout. No notification precision threshold has been validated.

Use strict ZIP export and restore into a fresh database and bucket. The checksummed index includes version history, decision metadata, links, lifecycle, replacements, reviews and current dismissals. Keep the archive private because it includes prior text. Older archives lack this coverage. The combined index and history limit is 10 MiB. Existing IDs are skipped. An error restoring attachments leaves the affected memory archived. Reconcile failures before activation. Retrieval events, votes and leases are excluded. A Markdown mirror alone cannot reconstruct this history.

Run `cd server && .venv/bin/python -m pytest tests/test_quality.py tests/test_backup.py` with synthetic Mongo and R2 fixtures.
