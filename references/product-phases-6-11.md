# Memory product plan · Phases 6–11

Proposed scope for Cloud Memory. These are product milestones, independent of the [workspace organization rollout](../rd/workspace-organization-phase9.md). Interfaces are proposals unless marked implemented. No deployment or migration is implied.

The first user journey is to start a task in one agent, switch tools, and resume with the right project decisions and a verifiable next action. Later phases improve the quality of those decisions, simplify capture and support team use.

## Local implementation status

[Implementation handoff](product-handoff.md) records working-copy state, verification evidence and the remaining release sequence.

Updated 15 December 2026. All six phases have implementations. Production readiness work and verification are recorded in [the release guide](production-readiness.md). The original checklist below remains the acceptance contract. An unchecked item may include a live release gate or functionality beyond the implemented slice. The table states the actual scope.

| Phase | Implemented and tested locally | Remaining release or functional gates |
|---|---|---|
| 6 | Budgeted context, importance, pins, local repository bindings, opt-in receipts, editable versioned votes, bounded shadow feedback and age ranking | Live semantic quality and scale evaluation. Delivered reranking requires MEMORY_CONTEXT_RERANK=1 and stays disabled by default. |
| 7 | Screened idempotent checkpoints, local/MCP/HTTP save and resume, checkout comparison, templates, decisions, lessons, onboarding and explicit Markdown export | Pilot with actual client sessions. Encrypted operator recovery includes checkpoints and evidence; ordinary ZIP exports omit them. |
| 8 | Structured conflicts, reviewed resolutions, replacement graph, effective history, timeline, health queues, conditional bulk actions and ZIP restoration | Live scale and detector precision. Markdown mirror omits replacement and historical state. |
| 9 | Secret screening, draft inbox, explicit structured extraction, reviewed consolidation and conditional archive reversal | External generation and unattended client hooks are not enabled. Consolidated views are actor-only with live source checks. |
| 10 | Chromium extension, macOS capture command and shortcut script, sample palette and review screens, on-demand digest and authenticated due checks | Native installation and user Keychain approval. The web service generates due in-app reports in the background; external email/push channels are not configured. |
| 11 | Stable password-account IDs, opt-in workspace grants, live access simulation, personal records and audited retrieval | Protected records use separate APIs and require replica-set transactions. Rollback guard and encrypted recovery are implemented. Disposable live tests and UI integration results are recorded in the release guide. |

[Context and continuity guide](continuity.md), [quality guide](quality.md), [capture guide](capture.md), [collaboration guide](collaboration.md).

The privacy model uses separate actor-bound summaries and protected records. Derived summaries verify sources on each read. Password sessions bind to account IDs. Old cookies require sign-in again. Username-only OAuth sessions cannot use actor-bound workflows. Infrastructure operators remain trusted.

Verification completed with 683 server tests passing and 11 skipped, six public guide checks passing, three Chromium logic tests passing, shell syntax checks, and desktop/mobile sample interactions in Chrome. The sample uses fictional data. The user explicitly approved the live UI port during production readiness. No deployment has occurred.

## Delivery sequence

| Phase | First usable release | Complete the phase with | Dependency |
|---|---|---|---|
| [6](#phase-6) | One budgeted context call | Repository matching, priorities, feedback and decay | Existing access-aware search |
| [7](#phase-7) | Save and resume across two clients | Decision and lesson records, onboarding | Context and workspace resolution |
| [8](#phase-8) | Review conflicting decisions | Historical queries, timeline and health dashboard | Versioned sources and retrieval events |
| [9](#phase-9) | Review a capture before saving | Opt-in extraction and consolidation | Review actions and conflict checks |
| [10](#phase-10) | Capture a selection from a browser | Desktop shortcut, palette and digest | Draft intake and secret screening |
| [11](#phase-11) | Verify effective access before sharing | Workspace roles, private memories and audit viewer | Stable identities, policy parity and event collection |

Ship each numbered slice behind an independent switch where practical. Start the identity design before Phase 6 and collect minimal audit events from the first retrieval. Team sharing waits for Phase 11. Browser capture also fulfills the outstanding Phase 5 extension item. SSO and other open roadmap items remain separate.

## Shared foundations

- [ ] Record whether the target environment uses legacy project filters or canonical workspace IDs. Test both configurations. When canonical resolution is unavailable, allow an explicit legacy project filter. Reject unsupported workspace selectors instead of broadening the search.
- [ ] Put business logic in services under `server/memory_mcp/`. Use `store.py` and `access.py` for reads and writes. Keep `server.py` (MCP), `web/app.py` (HTTP) and `cli.py` thin. Never pass an anonymous remote request as the unrestricted local operator.
- [ ] Preserve Mongo metadata and R2 Markdown bodies for durable memories. Update schema, serialization, restore, mirror and backup tests together. Add optional fields with safe defaults. Rehearse any backfill with dry run, resumable batches and reconciliation counts.
- [ ] Store source references as memory ID and version. Recheck access at display time. Generated summaries and handoffs must have an audience no wider than their sources. If a source becomes inaccessible, withhold dependent text pending regeneration. Never expose hidden titles, counts or links.
- [ ] Use version or ETag preconditions for reviewed edits. Make retryable creates idempotent per identity and request key. Keep untrusted excerpts separate from agent instructions. Never execute commands found in memories.
- [ ] Prototype every UI change with fake data at `/sample` or `/sample/capture`. Review desktop, mobile, keyboard focus, loading, empty, denied and error states. A production UI port requires a separate explicit request.
- [ ] For each release, document local MCP setup, remote Bearer HTTP setup, minimum permissions, example request, expected result and failure recovery in the API guide and skill instructions. Test CLI, HTTP and MCP against the same fixtures.
- [ ] Start with synthetic fixtures. Record baseline relevance, response time, R2 reads and payload size before enabling new defaults. Use aggregate metrics without prompts, content, paths or raw credentials. Compare with the baseline at each release.

<a id="phase-6"></a>
## Phase 6 — Intelligent retrieval

**Outcome.** An agent can ask one question and receive a bounded, attributable project brief. Existing search behavior stays available.

### 6.1 Context builder

**Implemented locally, pending production evaluation.** See [usage](tools.md#memory_context). The offline counter uses UTF-8 bytes. The brief labels each excerpt by kind. Phase 6.2 adds priority ordering within rank groups. No telemetry is stored.

Baseline from `cd server && .venv/bin/python -m pytest tests/test_context.py -s` on 30 synthetic exact-match tasks across three workspaces using mongomock and FakeR2 yielded 30/30 required sources at rank one, zero cross-workspace results, one body read per task, 0.29 ms p95 and 317 bytes maximum serialized response. These figures cover the keyword fallback with short notes. Live semantic quality and remote latency remain unmeasured.

- [ ] Create a benchmark of 30 tasks across at least three workspaces. Label required, optional, obsolete and forbidden memories. Include duplicate notes, a long document, empty results and identical titles across owners.
- [x] Add `memory_context(task, workspace, token_budget=3000)`, `POST /api/context` and `memory context`. Require read access. Initially require an explicit workspace or project. Validate a proposed 256–16,000 token range.
- [x] Fetch up to 40 authorized active candidates via `MemoryStore.search`. Preserve hybrid ranking and keyword fallback. Deduplicate by ID and repeated excerpt. Fetch bodies lazily with an initial cap of eight reads. Skip missing objects and return a partial-result warning.
- [x] Pack project rules, decisions, lessons and relevant notes in descending priority. Count headings, citations and excerpts with a named tokenizer. Return the rendered brief, source IDs, versions, ranking reasons, token count and truncation flag. Budget the brief including citations, excluding transport metadata. Trim at paragraph boundaries and omit entries that cannot fit.
- [ ] Return an empty brief when nothing qualifies. Never fill spare space from another workspace. Test exact boundary sizes, Unicode, unavailable embeddings, revoked access and prompt-like content.

### 6.2 Importance and temporary memories

**Implemented locally.** See [usage and limits](tools.md#importance-workspace-pins-and-expiry). The sample shows priority and pin or expiry labels. Production UI remains unchanged. The synthetic 30-task rerun returned every expected ID with one body read per task, 0.52 ms p95 and 378 bytes maximum JSON on the local fake stores.

- [x] Add optional `importance` values normal, important and critical, plus a separate workspace pin. Use existing `expires_at` for temporary knowledge. Only authorized editors may change shared priorities.
- [x] Retrieve eligible pins separately so a rule can appear without a keyword match. Cap pinned content at 25% of the brief initially. Rank critical, then important, then normal within comparable matches. Break ties by stable ID. Expiry and access always win.
- [x] Preview pin, expiry and reason labels in the sample. Verify legacy imports default to normal, a large pin cannot crowd out every match and an expired critical note never appears.

### 6.3 Automatic workspace selection

**Implemented locally for context reads.** [Binding commands and examples](tools.md#local-workspace-bindings) cover repository defaults, checkout overrides and recovery. Local CLI and stdio use the process working directory. Remote clients must supply an explicit selector. Mapping changes stay on the client and do not affect memory writes. The offline preview does not contact the database. Archived workspaces and permission checks are enforced on retrieval.

- [x] Add a local mapping command for repository remote and optional checkout path. Normalize SSH and HTTPS repository names, strip credentials and keep absolute paths local. Support worktrees and explicit aliases.
- [x] Resolve explicit selection, then exact local binding, then unique repository match. Show the chosen workspace and reason. Ask for selection on ambiguity. Reject inaccessible or archived mappings without fallback.
- [x] Test forks, renamed repositories, nested checkouts, detached HEAD, no Git and conflicting bindings. Confirm Memory and Second Memory never resolve to each other.

### 6.4 Feedback and gradual decay

Local receipt, vote, retention and comparison-mode service implemented. Delivered ranking stays unchanged. See [usage](continuity.md#feedback-and-audit).

- [ ] Issue a short-lived retrieval ID. Record returned source versions, actor, workspace and time separately from aggregate metrics. Add `memory_feedback` for useful, irrelevant or outdated, allowing one editable vote per actor and returned source. Require authenticated feedback permission and validate the retrieval.
- [ ] Run reranking in comparison mode first. Cap the combined feedback and age adjustment at 10% of normalized relevance. Exempt pins and critical rules from age penalties. Send outdated reports to Phase 8 review. Never archive based on usage.
- [ ] Compare required-source recall at five results with baseline by workspace. Check repeated votes, cold starts, old but useful decisions and disabled event storage. Enable adjustments only if recall holds or improves.

**Release gate.** No forbidden results or budget overruns across fixtures. Publish recall, p95 latency and read counts against baseline. Disable adjustments, auto-selection and context independently if a regression appears. Standard search remains the fallback.

<a id="phase-7"></a>
## Phase 7 — Cross-agent continuity

Local service, MCP, HTTP and CLI implemented. See [usage and storage limits](continuity.md).

**Outcome.** The user can resume work in another authorized client without pasting a transcript.

### 7.1 Save a checkpoint

- [ ] Define a versioned handoff template with objective, completed work, open tasks, blockers, next action, relative file paths, test outcomes, branch, commit, dirty-tree indicator and source versions. Treat repository metadata as optional client input.
- [ ] Add `memory_handoff_save`, `POST /api/handoffs` and `memory handoff save`. Store a Markdown memory with indexed session ID, sequence and workspace. Use a unique actor/session/request key for retries. Exclude raw diffs, environment values and transcripts by default. Screen for secrets before persistence using the Phase 9.1 contract.
- [ ] Preview the checkpoint and audience. An own-only token cannot share with another token automatically. Demonstrate with two clients using the same authorized identity, then verify denial with unrelated own-only tokens.

### 7.2 Resume safely

- [ ] Add `memory_handoff_resume`, `GET /api/handoffs/{id}` and `memory handoff resume`. Accept a specific ID or list the latest visible checkpoints for a workspace. Present a choice when multiple active sessions match.
- [ ] Compare saved branch, commit and file state with the receiving client's local report. Mark missing files, changed versions, uncommitted work unavailable on this machine and checks requiring rerun. Remote services never inspect the local checkout directly.
- [ ] Return the checkpoint plus a fresh Phase 6 brief within one budget. Keep resume read-only. Require an explicit action to mark complete or save a successor. Test concurrent saves, stale checkpoints and revoked source access.

### 7.3 Templates, decisions and lessons

- [ ] Introduce reusable Markdown templates for decisions, bug fixes, preferences, meeting notes and onboarding. Keep template ID and schema version separate from existing memory types.
- [ ] Decisions capture rationale, alternatives, effective date, affected components and review date. Lessons capture symptom, cause, fix, verification and prevention. Link evidence through existing related IDs.
- [ ] Offer a reviewed “Save lesson” action after completing a handoff. Test incomplete templates, optional fields, round-trip editing and retrieval by symptom.

### 7.4 Project onboarding

- [ ] Build `memory_onboard(workspace, token_budget)` using the context service. Group setup, conventions, architecture decisions, known pitfalls and current work. Cite every section and identify missing information.
- [ ] Offer a Markdown preview and explicit export. Rebuild on request so changed permissions take effect. Test an empty project, a new contributor and outdated setup instructions.

**Release gate.** Complete a two-client exercise with a changed branch, one failed test and a missing file. The second agent must identify the next action and all three discrepancies. Disable handoff routes if needed while retaining readable Markdown checkpoints.

<a id="phase-8"></a>
## Phase 8 — Knowledge quality and history

Local service and sample review screens implemented. See [resolution and recovery](quality.md).

**Outcome.** Users can tell which decision applies today and reconstruct what changed.

### 8.1 Conflict detection

- [ ] Start with decisions sharing a workspace, component and structured key, such as `ui.port`. Flag different values with overlapping effective dates. Use semantic similarity only to suggest pairs for review. Keep duplicate detection distinct.
- [ ] Create a review record keyed by sorted IDs and versions with evidence excerpts, reason, state and reviewer. Recheck both sources on display. Reopen dismissed cases only when evidence changes.
- [ ] Test true conflicts, equivalent wording, different environments and intentional changes over time. Measure precision on manually labeled pairs before enabling notifications.

### 8.2 Resolution and supersession

- [ ] Offer keep both with a reason, edit, merge, defer or supersede. Preview changes and require write access to every affected record. Reuse existing merge and history where applicable.
- [ ] Store directed replacement edges with effective time, actor and reason. Reject cycles and cross-workspace replacements initially. Use conditional updates and a resumable operation record for partial failures.
- [ ] Exclude superseded entries by default from current context and current search. Preserve lifecycle status and history. Provide explicit historical inclusion and an audited reversal. Hide inaccessible successor details.
- [ ] Test A → B → C, conflicting reviewers, reversal, archived successors, deleted targets and failed writes. Flag unresolved chains for review instead of silently reviving obsolete advice.

### 8.3 Temporal queries and timeline

- [ ] Distinguish when a fact applied from when it was recorded. Add `as_of` for effective dates and a separate recorded-history view. Use UTC and half-open intervals. Label inferred dates.
- [ ] Reconstruct eligible versions from history and replacement edges before ranking. Apply current access checks and exclude permanently deleted material. Report missing historical coverage instead of substituting current text.
- [ ] Build a paginated sample timeline for creates, edits, restores, decisions and replacements. Start recording archive and unarchive events prospectively. Test boundary timestamps and gaps before event collection began.

### 8.4 Health dashboard

- [ ] Combine duplicate groups, pending conflicts, overdue reviews, missing embeddings, broken links and unused memories into filtered queues. Label usage as “no retrieval observed since tracking began” when coverage is incomplete.
- [ ] Give each issue a preview and action such as re-embed, link, dismiss, resolve or schedule review. Recheck permissions for every bulk action and report partial failures. Never delete automatically.
- [ ] Show raw counts and coverage first. Defer a composite score until users can validate its weighting. Test totals against visible list results and recompute after every resolution.

**Release gate.** A fixture changing port 8080 to 8787 returns the correct value before and after the effective date. Reversing the decision restores the prior view. Pause detectors independently while keeping confirmed replacement filters active.

<a id="phase-9"></a>
## Phase 9 — Reviewed automatic capture

Reviewed draft flow and structured extraction implemented. See [capture setup](capture.md).

**Outcome.** Useful knowledge enters Memory with evidence and an explicit approval step.

### 9.1 Secret screening

- [ ] Deliver the minimal shared scanner before Phase 7 saves. Scan client-side before upload where supported and server-side before logging, embedding, extraction or persistence. Detect common credential formats, private keys and likely secret assignments. Treat entropy alone as a warning.
- [ ] Block high-confidence matches and offer redaction followed by a fresh scan. Show category and location only. Disable request-body logging for capture routes. Explain that screening cannot guarantee detection.
- [ ] Use synthetic canaries in tests. Verify blocked text never reaches Mongo, R2, logs, analytics or external providers. Test ordinary hashes, code examples and split lines.

### 9.2 Approval inbox

- [ ] Add authenticated draft creation, listing, editing, approval and rejection under `/api/capture/drafts`. Store screened drafts separately in Mongo, creator-only, with a proposed seven-day expiry. Enforce expiry on reads even before TTL cleanup.
- [ ] Preview title, content, evidence, workspace, tags, audience and similar memories. Allow edit, reject, save new or update an existing version. Keep drafts out of search, webhooks, exports and embeddings.
- [ ] Claim the draft conditionally, recheck permissions, rescan edits and save through the existing store. Reconcile interrupted approvals by idempotency key. Remove draft content after resolution. Test double-click, timeout, revoked access and stale edits.

### 9.3 Conversation extraction

- [ ] Start with user-selected text or a client-provided session summary. Add opt-in end-of-session hooks only for clients that expose them. Show exactly which content will leave the device.
- [ ] Extract proposed decisions, preferences, lessons and tasks with supporting text spans. Start with structured client output. Require explicit provider configuration and consent before external generation. Existing embedding configuration alone does not enable generation.
- [ ] Reject unsupported claims and invalid schemas. Compare candidates with existing knowledge and route duplicates or conflicts to review. Limit drafts per session and deduplicate retries. Test quoted instructions, speculation and repeated conversations.

### 9.4 Consolidation

- [ ] Use existing duplicate clusters and explicit links to propose a summary within one workspace and compatible audience. Preserve disagreements and cite each source version.
- [ ] Require a side-by-side review. Save the summary first, verify it, then offer a separate optional archive action for originals. Retain a list of changed IDs for reversal.
- [ ] Invalidate previews when sources change. Test partial archive, missing references and narrower source permissions. Without a generation provider, provide an editable outline.

**Release gate.** A selected conversation produces reviewable drafts, zero unapproved memories and exactly one durable write per approval. Disabling extraction leaves manual review and expiry working.

<a id="phase-10"></a>
## Phase 10 — Everyday access

Client source packages and sample interactions implemented. See [native installation](capture.md) and [digest delivery](continuity.md#in-app-digest-delivery).

**Outcome.** Users can capture and retrieve knowledge without interrupting their current task.

### 10.1 Browser extension

- [ ] Start with a Chromium extension using an explicit selection or toolbar action. Request access only to the active tab when invoked. Preview selected text, title and sanitized URL. Remove query parameters and fragments by default.
- [ ] Pair with the configured Memory instance via a scoped authorization flow. Implement draft-only admission before distributing the extension. Keep credentials out of page scripts. Support revocation and sign-out.
- [ ] Send screened text to Phase 9 drafts. Avoid server-side URL fetching in the first release. Test restricted pages, offline retry, duplicate clicks and expired credentials. Keep unsent text in memory unless encrypted local storage is explicitly enabled.

### 10.2 Desktop quick capture

- [ ] Implement a macOS shortcut invoking `memory capture --stdin` with selected text. Open a small preview for destination, template and tags. Allow manual paste when the application provides no selection.
- [ ] Reuse local workspace mappings and the draft endpoint. Never poll the clipboard or pass content as command arguments. Test cancellation, large selections, unavailable server and shortcut collisions.
- [ ] Publish setup and uninstall instructions. Add other operating systems after validating the shared CLI contract.

### 10.3 Command palette

- [ ] Prototype Cmd/Ctrl+K in the sample with recent workspaces, search, capture, resume and review. Separate navigation from mutations. Require confirmation for destructive operations.
- [ ] Debounce search, cancel stale requests and clear results when identity or workspace changes. Support arrow keys, Enter, Escape, focus return and a touch trigger.
- [ ] Test screen reader labels, mobile layout, permission changes and empty results. Store no sensitive query history by default.

### 10.4 Daily digest

- [ ] Start with an on-demand in-app report of new decisions, changed rules, open handoffs and overdue reviews. Include links and a visible time window. Suppress empty reports.
- [ ] Add opt-in scheduling by user timezone and delivery channel. Use a unique user/date/channel key, bounded retries and a last-success cursor. Recheck access at delivery. Send counts and an authenticated link by default for external channels.
- [ ] Test missed runs, timezone changes, revoked access, duplicate workers and unsubscribe. Keep scheduling disabled until stable user identities are available.

**Release gate.** Capture a browser selection and desktop selection into the expected inbox, approve one and find only that entry in search. Disable each client or scheduled job independently without losing approved memories.

<a id="phase-11"></a>
## Phase 11 — Collaboration and privacy

Protected HTTP pilot is opt-in. See [identities, permissions and limitations](collaboration.md).

**Outcome.** Users can predict who can access a memory and verify what was returned.

### 11.1 Workspace permissions

- [ ] Inventory password sessions, OAuth clients, API tokens, local operators and existing workspace management rights. Introduce a stable user principal separate from token provenance. Never infer a human owner from a token name. Leave ambiguous legacy records unassigned.
- [ ] Define workspace viewer, editor and manager grants. Compose membership with existing operation scopes, own/all, tag and scope restrictions. A role cannot widen a credential's existing limits. Separate membership administration from content access.
- [ ] Build a dry-run policy comparison for legacy and proposed results. Review every newly allowed read and unexpected denial. Test invitation acceptance, removal, token rotation, last-manager protection and account suspension.

### 11.2 Access simulator

- [ ] Extend the existing token scope preview with a server-side check for a chosen principal, operation and resource. Cover read, search inclusion, create, update, archive, delete and export.
- [ ] Run the same policy code as the live operation without performing it. Show the deciding rule and suggested permission change to authorized managers only. Conceal resource details outside the operator's own visibility.
- [ ] Compare simulated and real decisions using parameterized tests for roles, own/all, allowlists, archived records and revoked memberships. Require parity before enforcing new rules.

### 11.3 Private memories

- [ ] Add explicit personal visibility tied to a stable user ID. Require an authenticated user for creation. Keep existing visibility unchanged for legacy records. Require an explicit preview before changing a personal memory to shared.
- [ ] Enforce privacy on direct reads, snippets, links, history, graphs, duplicates, context, handoffs, exports, caches, digests and webhooks. Block access through unrelated all-access tokens and workspace manager roles.
- [ ] Document the trust boundary for unrestricted local operators, infrastructure administrators and backups. Decide whether operator access is acceptable before launch. If operator-proof confidentiality is required, design separate key ownership and recovery first.
- [ ] Test private-to-shared transitions, revoked users, account deletion, orphaned records and stale clients. Prevent rollback to a server that ignores private visibility while private records exist.

### 11.4 Retrieval audit

- [ ] Extend Phase 6 event collection and existing audit infrastructure with request ID, principal, client, operation, returned IDs and versions, timestamp and outcome. Distinguish results returned from feedback confirming usefulness.
- [ ] Add a permission-filtered audit view by memory, agent and date. Redact inaccessible targets. Protect audit access itself and record exports. Define retention, deletion and incident procedures before enabling history.
- [ ] Test pagination, concurrent requests, retention expiry and audit write failure. Make missing coverage visible. Decide which protected operations must fail closed if recording is unavailable.

**Release gate.** Run the full identity matrix across HTTP, remote MCP and trusted local paths. Require zero unauthorized reads and exact simulator parity. If enforcement fails, disable sharing and deny protected reads until repaired. Never roll back by removing privacy checks.

## First implementation backlog

| Order | Deliverable | Evidence required to close |
|---|---|---|
| 1 | Add synthetic tasks and policy fixtures under `server/tests/` | Baseline report with expected source IDs and forbidden results |
| 2 | Build a read-only context service in `memory_mcp/context.py` | Deterministic packing, budget, fallback and permission tests |
| 3 | Expose MCP, HTTP and CLI adapters | Equivalent source lists for equivalent identities and filters |
| 4 | Add minimal retrieval events and documentation | Redaction tests, retention settings and a working two-client example |
| 5 | Add pins and repository resolution | No cross-project matches, reproducible ranking and manual override |
| 6 | Evaluate feedback and decay in comparison mode | Recorded relevance and latency comparison, explicit enable or defer decision |
| 7 | Deliver the screening prerequisite and handoff pilot | Successful resume with changed checkout and unrelated-token denial |

## Release checklist for every phase

- [ ] Run targeted tests, then the full server suite from `server/` using `python -m pytest`. Include the existing access, MCP authorization, organization, store, backup and UI contract suites as applicable.
- [ ] Exercise disposable Mongo and R2 fixtures for persistence changes. Restore a backup and verify ownership, visibility, links and content. Check retry behavior after an interrupted write.
- [ ] Review sample screens before any production port. Record outstanding limitations and accessibility findings.
- [ ] Document the feature switch, prerequisites, migration status, verification command and rollback path. Pilot in a test workspace before expanding access.
- [ ] Record the release decision with measured results. Update the roadmap only when a milestone actually ships.
