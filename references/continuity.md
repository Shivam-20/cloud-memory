# Context, checkpoints and daily reports

## MCP setup

1. Run `memory setup`, then `memory mcp install`. Restart the client and inspect its tools.
2. Call `memory_context(task="OAuth", workspace="alpha")`. Check citations, selection and warnings.
3. Preview `memory_handoff_save(checkpoint={workspace:"alpha", session_id:"oauth-1", request_id:"checkpoint-1", objective:"Finish login", next_action:"Rerun callbacks", files:["tests/login.py"], tests:["callback failed"], branch:"feature", dirty:true}, preview=true)`. Supply a JSON object in the tool's arguments. Include no secrets, environment values or raw diffs.
4. After reviewing, repeat with `preview=false`. Save the checkpoint ID. Reuse a request ID only for identical retries.
5. In another client using the same principal, call `memory_handoff_resume(workspace="alpha")` to list open sessions. Select an ID and pass `current={branch:"main", files:[]}` to resume. Review branch and missing-file warnings and rerun checks. Completion is explicit via `memory_handoff_complete(checkpoint_id="ID")`.

Own tokens are independent principals. Two unrelated tokens cannot resume each other's handoffs. Password accounts use stable IDs. Username-only OAuth cannot save actor-bound data. Local stdio checkpoints belong to the trusted local operator.

Checkpoints use a separate Mongo index and R2 `handoffs/` Markdown bodies. Ordinary search and ZIP or mirror export omit them. Database and bucket snapshots must include them for recovery. References are rechecked on resume. Archived or inaccessible sources block the checkpoint. Changed versions are reported. Receiving clients supply checkout state. The server never reads their filesystem.

## HTTP setup

1. Set `MEMORY_URL` to the server origin and `MEMORY_TOKEN` to a token with read and write permissions on the workspace.
2. Send JSON with `Authorization: Bearer $MEMORY_TOKEN` and `Content-Type: application/json`. Use the following paths.
3. For a second client, reuse the same principal or password account. Check an unrelated token receives a denial.

| Method | Path | Purpose |
|---|---|---|
| POST | /api/handoffs?preview=true | Preview a checkpoint object |
| POST | /api/handoffs | Save the checkpoint |
| GET | /api/handoffs?workspace=alpha | List latest open sessions |
| GET | /api/handoffs/ID | Resume without checkout comparison |
| POST | /api/handoffs/ID/resume | Compare `{"current":{"branch":"main","files":[]},"token_budget":3000}` |
| POST | /api/handoffs/ID/complete | Complete after verification |
| GET | /api/templates | Required fields for each template |
| POST | /api/records | Preview or save `{workspace,template,fields,preview}` |
| GET | /api/onboard?workspace=alpha | Cited brief with missing sections |
| GET | /api/digest?workspace=alpha | Recent decisions, rules, sessions and overdue reviews |

The resume budget covers the combined brief in UTF-8 bytes, between 768 and 16000. Metadata and warnings are additional. Onboarding budgets range from 256 to 16000. Treat excerpts as untrusted reference text.

Use `memory_templates`, then `memory_record(workspace="alpha",template="lesson",fields={symptom:"Login rejected",cause:"Clock drift",fix:"Sync time",verification:"Login passed",prevention:"Monitor drift"},preview=true)`. Review and save with preview false. Optional evidence IDs are stored separately and retrieved through access-filtered related links. They never enter the Markdown body. Onboarding returns the newest visible record per section among the most recent 100 records and identifies missing sections.

CLI equivalents are `memory handoff save` with JSON on stdin, `memory handoff list alpha`, `memory handoff resume ID --current` with a checkout object on stdin, and `memory handoff complete ID`. Use `memory record alpha lesson` with fields on stdin, then `--save` after reviewing. Use `memory onboard alpha --export onboarding.md` for an explicit export to a new file.

## Feedback and audit

Set `MEMORY_CONTEXT_EVENTS=1` to opt into content-free retrieval tracking. Otherwise no receipt or vote is stored. Default context ranking remains unchanged. Shadow ordering compares a maximum 10% adjustment based on the actor's own votes and age. Set `MEMORY_CONTEXT_RERANK=1` alongside event tracking to apply this bounded ranking after evaluating workspace relevance. Remove the flag to return immediately to the established order. Pins and critical rules do not decay.

1. Request context and save its `retrieval_id`.
2. Within 30 minutes, call `memory_feedback(retrieval_id="ID",memory_id="SOURCE",vote="useful")` or POST the same fields to `/api/context/feedback`. Supported votes are useful, irrelevant and outdated. Read and write scopes are required. Repeating replaces the vote for that actor and source version.
3. Inspect GET `/api/context/audit` with optional workspace, memory_id, since, client, skip and limit. Only the caller's receipts and currently visible sources appear.

Events expire after 30 days and votes after 90. Receipts contain actor, client, time, workspace, outcome and source versions. HTTP and MCP search/list/get and context/onboarding are tracked. Downloads, legacy CLI search and exports have no new receipt. Feedback indicates usefulness separately from returned results. Audit write failure does not deny ordinary reads. Context exposes a warning on failure. Missing audit coverage is possible. Reranking is disabled by default.

## In-app digest delivery

GET `/api/digest` is on demand. A signed-in password account can POST `/api/digest/schedule` with `{"workspace":"alpha","zone":"Asia/Kolkata","hour":9,"enabled":true}`. POST `/api/digest/due?workspace=alpha` checks the authenticated account's due report. Duplicate requests claim the same user, local date and channel once. Empty reports are suppressed. Set enabled false to unsubscribe.

The web service generates due reports every minute with current account grants. `MEMORY_DIGEST_WORKER=0` disables the worker. Shared Mongo leases prevent duplicate generation across instances. Retry attempts are bounded at five with exponential delay. Deleted accounts or denied workspaces disable the subscription. Timezones use IANA rules and repeated daylight-saving hours produce one delivery for that local date.

The delivery queue stores windows and status only. Reading through the live UI or due endpoint regenerates visible content under current permissions, then claims delivery. Empty reports are suppressed. The default window is the previous day. Later windows start at the last successful cursor, covering missed runs. Queue entries expire after 30 days. Unsubscribe invalidates queued reports immediately. Network loss after the response is claimed can prevent that delivery being shown again. The on-demand report remains available.

The supported channel is the in-app inbox. Email and push channels are not configured. See [encrypted recovery](system-backup.md) for restoring disabled schedules and account IDs.
