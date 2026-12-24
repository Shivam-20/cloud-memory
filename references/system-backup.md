# Offline recovery of private Memory data

Use the local operator CLI for protected recovery. The HTTP ZIP export, ordinary CLI ZIP and Markdown mirror omit private handoffs, collaboration records and summaries. The encrypted operator archive includes them. No MCP or HTTP operation can request it.

## Scope and preparation

1. Work on a trusted host. Use a dedicated private bucket and a Mongo database with access restricted to recovery operators. Keep all service instances, clients, background jobs and administrative writers offline during both export and restore. Do not restore over an existing environment.
2. Install the current server package and use the source configuration. Verify the Mongo database name and R2 endpoint and bucket without printing secrets. Ensure existing accounts have stable principal IDs. Complete any pending handoff writes, memory mutation recovery and interrupted replacement reviews.
3. Use a separate high-entropy backup passphrase stored outside the archive. The CLI prompts with hidden input. For unattended runs inject `MEMORY_BACKUP_PASSPHRASE` through a secret manager. Keep the secret out of arguments, logs and shell history. The minimum length is 16 characters. Losing the passphrase makes the archive unrecoverable.
4. Run `memory system-backup /private/path/instance.mem`. The output must be a new file. The CLI uses mode 0600 and encrypts the entire BSON snapshot with AES-256-GCM, a random salt and nonce, and a key derived with scrypt. It checks that the exported Mongo state remained stable across the R2 reads. The implementation holds the archive in memory and limits it to 100 MiB. Larger installations require coordinated infrastructure snapshots.

The snapshot covers ordinary memories, history, version metadata, replacement edges, review records, workspace and tag definitions, saved views, evidence links, handoff counters and Markdown, creator-only summaries, digest settings, account principal IDs, protected records and accepted memberships. It keeps Mongo IDs intact and preserves the separation of protected collections from ordinary readers.

Credentials, API tokens, sessions, OAuth state, signup requests, invitations, pending share previews, capture drafts, digest deliveries, audit and feedback logs, webhooks, tracking data, locks and local configuration are excluded. Apply the separate operational retention policy to logs and audit records. The snapshot does not replace a full database disaster recovery plan.

## Restore drill

1. Switch the operator CLI to a fresh, isolated Mongo database and an empty private bucket. Verify both targets independently. The Mongo role must be able to create indexes and rename staging collections in this database. The R2 credentials need list, read and conditional create permissions. Keep collaboration disabled and services stopped.
2. Run `memory system-restore /private/path/instance.mem`. The default is a dry run. Verify the timestamp, source collection counts and expected object count. Authentication, archive shape, object identities and destination checks run before writing. A wrong passphrase or damaged archive fails without writes.
3. Run `memory system-restore /private/path/instance.mem --apply`. R2 writes use create-only conditions. The restore records destination ETags, checks the uploaded Markdown and staged Mongo documents, and publishes each collection by rename. Mongo and R2 do not share a transaction. A recovery journal blocks new ordinary store and shared database clients during publication. Keep existing clients offline.
4. If interrupted, preserve the destination and repeat the dry run and apply with the same archive. A different archive, unrelated object, changed document or unexpected collection blocks recovery. Never clear the journal or manually promote staged data. If reconciliation fails, preserve diagnostics and use another empty isolated destination.
5. Compare restored counts, owner filters, evidence links, a versioned edit and historical search against the source. Check a handoff with an authorized identity and a denied identity. Verify that a second member cannot read another member's personal record, and that missing or revoked sources block dependent views.
6. Restored accounts and digest schedules are disabled. Reconcile grants and account status against the latest revocations before reactivation. Rotate session secrets, reset passwords, reissue credentials, review old token grants and explicitly enable individual schedules as appropriate. An unrelated replacement token cannot inherit actor-bound content. Do not remap IDs by username or display name. Only then evaluate service activation under the deployment guard.

Run `cd server && .venv/bin/python -m pytest tests/test_backup.py` for the isolated Mongo and R2 fixture drill. It does not establish live Atlas rename permissions, R2 behavior, operational throughput or a production recovery time.
