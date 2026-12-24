# Cloud Memory implementation handoff

Saved 16 December 2026. This is the continuation point for the Phases 6–11 implementation and production-readiness work. Use it alongside the [phase plan](product-phases-6-11.md) and [release guide](production-readiness.md).

## Working copy

- Repository is `/Users/shivam/Dev/Projects/memory`, the Cloud Memory project with Mongo and R2. Second Memory is a separate product and checkout.
- At handoff the branch was `agents/create-new-branch` at `1985990`. Implementation spans modified and untracked files in this working copy. A branch switch or new checkout by itself will omit those changes. Review `git status --short` before moving work.
- Keep existing user changes, including the unrelated `.commandcode/` directory. The user explicitly approved the live UI port during production-readiness work. No commit, push, deployment or production data change was made for this handoff.
- Product Phases 6–11 are separate from the workspace organization migration that also uses phase numbers. For deployment and authorization prerequisites use the current project instructions, [workspace rollout](../rd/workspace-organization-phase9.md) and [OCI deployment guide](deploy-oci.md).

## What is in the working copy

| Phase | Implementation and decisions | Main entry points |
|---|---|---|
| 6 | Budgeted context, local Git workspace bindings, importance and pins, versioned actor-specific feedback, bounded optional reranking. Local selection never applies to remote requests. Reranking is off by default. | `context.py`, `workspace_bindings.py`, `retrieval.py` |
| 7 | Screened, idempotent checkpoints and versioned templates. CLI, MCP and HTTP support resume, source checks, checkout comparison and onboarding. Checkpoints use separate Mongo indexes and R2 Markdown. | `continuity.py`, `product_cli.py`, `product_tools.py`, `web/product.py` |
| 8 | Structured conflicts, versioned resolution, effective dates, history, timeline, health queues and conditional archive or restore. History checks both current and snapshot permissions. ZIP backup preserves quality history and replacement data. | `quality.py`, `store.py`, `backup.py` |
| 9 | Draft-only device pairing, secret screening, explicit structured extraction and reviewed approval. Consolidated summaries stay in separate actor-bound storage and recheck source access and versions on each read. | `capture.py`, `web/capture.py` |
| 10 | Chromium capture, macOS shortcut script, review and command dialog, and in-app digests. A background worker prepares reports under Mongo leases. Delivery recomputes visible content at read time. | `clients/`, `digest.py`, `web/static/product-ui.js`, `web/static/product-ui.css` |
| 11 | Stable password account IDs, isolated protected records, transactional workspace grants, access simulation, opt-in retrieval audit and release compatibility checks. Encrypted operator recovery includes protected records, handoffs and evidence links. | `collaboration.py`, `web/collaboration.py`, `system_backup.py`, `release_guard.py`, deploy scripts |

The production page now loads the product UI assets through the existing asset versioning mechanism. The review dialog covers drafts, digests, sessions, onboarding, priority, health, timeline, audit and collaboration. JavaScript syntax is verified. Browser interaction and API contract sign-off for this live port are still open in this handoff. The service worker caches allowlisted shell assets and removes old private data caches. Protected access stays server enforced.

Consolidation copies, handoffs and audit use actor-bound identifiers. An unbound username-only OAuth identity cannot access actor-bound features. Older password cookies require a fresh sign-in. Protected collaboration remains opt-in and assumes trusted infrastructure operators. It requires transactional Mongo. The operator archive excludes credentials and reactivatable access tokens and restores users and schedules disabled. The restore target must be isolated. An unfinished recovery journal blocks normal startup.

## Verification recorded so far

| Check | Evidence |
|---|---|
| Prior all-phase local implementation | 683 server tests passed, 11 skipped. Chrome sample interactions passed at 1280px and 390px. |
| Production-readiness focused checks | 41 context, digest, feedback and MCP tests passed in one targeted run. 26 recovery and compatibility checks passed with 1 skipped. |
| OAuth cache policy regression | A full run exposed 16 OAuth failures caused by replacing an existing cache header. The middleware now preserves that header. The focused OAuth rerun passed all 24 tests. |
| Client and static checks | Three Chromium logic tests passed. Shell syntax and working-copy whitespace checks passed. The current live product UI JavaScript passes Node syntax checking. |
| Evidence still needed | A full server run after the final UI and cache changes, live product UI browser tests, a real disposable replica-set transaction run, and a disposable Mongo plus object-store restore drill. |

Earlier aggregate counts describe earlier working-copy states. Use fresh final results for a release decision.

## Resume in this order

1. Read this handoff and compare the working-copy diff against the [phase plan](product-phases-6-11.md). Run the full suite from `server/` with `.venv/bin/python -m pytest -o addopts= -q`. Check the final counts and skip reasons. Resolve any remaining test failures before updating release status.
2. Exercise the live review dialog at desktop and mobile widths with a disposable backend. Cover keyboard and focus behavior, fresh and denied responses, stale workspace or identity changes, draft approval, checkpoint resume, priority updates, digest scheduling and protected membership actions. Review `product-ui.js` against actual route payloads. Prior sample-only Chrome checks do not cover the live port.
3. Run the Chromium extension smoke in `scripts/ui-e2e/capture-extension.mjs` with Playwright Chromium and the disposable local fixture. Verify native macOS Keychain prompts and shortcut installation separately with a test account. See the [capture guide](capture.md).
4. Run `test_replica_set_transaction_and_revocation` and `test_operator_disposable_replica_and_object_store` with a disposable loopback replica set. The optional MinIO fixture exercises the object-store protocol. Verify the systemd compatibility guard and denied downgrade on a disposable host. Docker socket access was blocked inside the sandbox after Docker Desktop was opened. No successful live fixture run was captured here. See [collaboration](collaboration.md) and [operator recovery](system-backup.md).
5. Record live context relevance, conflict precision and run-time performance against a representative test corpus before changing defaults. The original plan uses shadow evaluation before ranking rollout. Continue to treat external generation, unattended client hooks, external digest channels and collaboration through ordinary MCP as outside the implemented release scope.
6. Update this handoff, the release guide and rollout checklist with fresh evidence. Keep deployment separate from readiness verification. Production rollout, commits and pushes require the user’s explicit direction under this project’s instructions.

[Continuity and API usage](continuity.md) · [Decision quality](quality.md) · [Release configuration](production-readiness.md)
