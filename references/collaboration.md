# Workspace collaboration pilot

**Release decision — disabled by default.** Use a disposable workspace. The pilot has a dedicated HTTP API and its own Mongo collections. Existing memories retain their current permissions. Invitations do not change access to ordinary memories.

## Setup and identities

1. Configure password authentication, canonical workspace authorization (`MEMORY_ORG_AUTH=1`) and the matching organization migration and dual writes (`MEMORY_ORG_DUAL_WRITE=1`). Create an active workspace and any required tags. Use its canonical slug.
2. Keep `MEMORY_COLLABORATION` unset outside the pilot. To enable the pilot, set it to `1` and restart the server. Both the feature flag and canonical authorization are required. Disabled routes return HTTP 404 for valid authenticated requests.
3. Use an admin password session to list users. Copy the stored account's `principal_id` from the users API. Existing accounts receive a unique `usr_` ID once during users collection setup, including when this pilot is disabled. Newly created accounts get fresh IDs. A reused username does not reclaim an old account's data. Password cookies without the current account ID require sign-in again.
4. Give the first manager `workspace:manage` and access to the workspace. Keep at least two active managers before rotating credentials or suspending an account. Removal via membership administration protects the last active manager. Account deletion, suspension and credential expiry can still strand a group. Recovery requires a trusted database operator and review of the original IDs.

| Caller | Protected access |
| --- | --- |
| Stored password account | Uses its stable user ID, current account permissions and accepted grants. Only these accounts can own personal records. |
| Environment administrator | Can initialize a group for another principal. Has no implicit protected content access. |
| API token | Uses `token:<id>`, independently of its creator, label and `for_user`. A replacement token requires a fresh invitation. |
| OAuth backed by an API token | Uses the active source token ID and the delegated operation scopes. |
| Username-only OAuth, anonymous requests and open local mode | No protected access. No stable account association is inferred. |
| Local CLI and MCP, remote MCP | Ordinary retrieval tools have no protected collection adapter. Use HTTP for protected operations. |

Viewer grants allow reads, search and export. Editor grants add create, update, archive and delete. Manager grants include editor capabilities and allow managing grants and running the simulator when the caller also has `workspace:manage`. Every content operation still requires the relevant credential scope, own/all access, canonical workspace, tag and memory scope permissions. A manager cannot read a member's personal records.

## HTTP walkthrough

Use `POST /api/collaboration/{workspace}/{action}` with JSON. Sign in via `POST /api/login` and keep the returned cookie, or send an API token as `Authorization: Bearer <token>`. Never send both when checking identities. Successful responses contain `ok` and `result`. Responses use `Cache-Control: private, no-store`.

1. As an admin, call `bootstrap` once with `{"principal":"usr_MANAGER"}`. The principal becomes the group's first manager.
2. As that manager, call `invite` with `{"principal":"usr_MEMBER","role":"editor"}`. As the invited account, call `accept` with `{"principal":"usr_MEMBER"}`. A manager can cancel an invitation or revoke membership with `remove` and the same principal. To change roles, remove and reinvite.
3. As an editor, call `create` with `{"content":"Example","visibility":"personal"}`. Personal is the default. Specify `"shared"` explicitly to create a new shared record. Optional `tags` must already exist and be active. The scope is always project. Keep the returned `id` and `version`.
4. Call `read` or `export` with `{"id":"ID"}` for one record. Call `search` with `{"query":"example"}` for up to 50 active records by case-insensitive substring. Archived records remain available by ID. Call `update` with `{"id":"ID","version":1,"content":"Revision"}` for a body replacement. Use `archive` or permanent `delete` with the current ID and version.
5. To share an existing personal record, the owner calls `preview-share` with `{"id":"ID","version":1}`. Review the full record, workspace and audience, including future members. Confirm with `share` using `{"id":"ID","version":1,"preview":"RETURNED_SECRET"}`. The single-use secret expires after five minutes. A new preview, record change or membership revision invalidates the old secret. Refresh after HTTP 409. Sharing is one-way.
6. To compare permissions as a manager, call `simulate` with `{"principal":"token:TOKEN_ID","operation":"read","id":"ID"}`. For create, omit the ID and supply proposed visibility and tags. Search simulation checks inclusion eligibility by ID. Only resources readable by the manager can be probed. Inaccessible and absent targets both yield HTTP 403.
7. To dry-run existing workspace data, replace `id` with `legacy_id`. This evaluates the resource as shared, without fetching its R2 body or assigning a creator. Review `legacy_allowed`, `allowed`, `change`, `rule` and `suggestion` for each credential and operation. Investigate every new allowance and unexpected denial. The simulator compares authorization after authentication. It cannot predict IP filtering, OAuth delegation, record version conflicts or text relevance.

## Trust boundary and rollback

Mongo stores protected bodies and metadata together in `collaboration_records`. Grants live in `collaboration_groups` keyed by immutable workspace ID. Do not configure either as the ordinary memory collection. Ordinary Mongo indexes, R2 bodies, histories, snippets, graphs, links, duplicates, context, handoffs, caches, digests, webhooks and ZIP or mirror exports never receive these records. This isolation also keeps older ordinary readers from discovering private content. Deleted accounts leave their personal records inaccessible. Recreating the workspace slug cannot recover them.

Infrastructure and unrestricted local operators with database or backup access can read these bodies. This is acceptable only for a trusted-operator pilot. For stronger confidentiality, defer launch until independent key ownership, encryption and recovery are designed. Protect full database snapshots separately and restore users, workspace IDs, grants and records together into an isolated environment. Revalidate revocations before enabling any restored copy. Legacy ZIP backups omit protected records entirely.

For operator recovery, stop writers and use `memory system-backup FILE`. Point a separate configuration at an empty isolated Mongo database and R2 bucket. Run `memory system-restore FILE` for the verification plan, then `memory system-restore FILE --apply` on that disposable target. Recheck memberships, reset credentials and review access before enabling accounts. A pending restore journal blocks application startup.

Disable `MEMORY_COLLABORATION` and restart to close the pilot. Keep both collections isolated. Never copy their contents into the legacy index or R2. The deployment scripts require protocol 1 or later even when sharing is off. Keep a compatible previous build ready before upgrading. An automatic rollback to an older build will be refused, so a failed upgrade may require deploying a corrected build. OCI host-release installs a persistent systemd pre-start check outside the release directory. It checks the target source, installed package and restore journal in the service environment. This requires sudo access to install the drop-in and reload systemd, and MongoDB must be reachable on startup. Reinstall old post-receive hooks before deploying by git.

## Transactions and verification

A replica set or transaction-capable sharded MongoDB is required. Every protected operation acquires write locks on the workspace and calling user or source token in a snapshot transaction. This serializes membership changes with content operations across workers. Short-lived lock fields are removed before commit. The service rechecks current grants and commits with majority acknowledgement. Revoking access cannot recall a response that has already committed. Transaction failure never falls back to unguarded access.

1. Run `cd server && python -m pytest tests/test_collaboration.py tests/test_release_guard.py tests/test_backup.py tests/test_users.py tests/test_api_tokens.py tests/test_auth_hardening.py`. The in-memory fixture serializes workers with a local lock and cannot verify real transaction semantics.
2. For the real transaction test, start a disposable, isolated MongoDB replica set bound only to loopback. Wait for the writable primary. Point `MEMORY_TEST_REPLICA_PORT` at that primary, for example `MEMORY_TEST_REPLICA_PORT=27131 python -m pytest tests/test_collaboration.py -k replica_set`. This test creates and drops its own random database on 127.0.0.1, aborts an insert, then races an update against member removal and checks that subsequent writes are denied. Never use a tunnel to a live service.
3. From the repository root, inspect `MEMORY_DEPLOY_DRY_RUN=1 ./scripts/deploy-oci.sh host-release "$PWD"`. Test both a compatible previous build and a refused downgrade on a disposable host. Confirm the service does not start during an interrupted restore. Do not deploy until the live identity matrix, restore drill and replica-set tests pass.
