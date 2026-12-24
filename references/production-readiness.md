# Product release verification

This release adds context, continuity, quality review, capture clients, scheduled digests and protected collaboration. Use the current source tree and matching installed package. The implementation remains uncommitted until an explicit commit request.

See the [implementation handoff](product-handoff.md) for current verification evidence and open release gates.

## Configuration

| Setting | Default and behavior |
|---|---|
| MEMORY_CONTEXT_EVENTS | Unset disables new receipts and feedback. Set to 1 for content-free retrieval tracking. |
| MEMORY_CONTEXT_RERANK | Unset preserves established ranking. Set to 1 with events enabled to apply bounded feedback and age ranking. |
| MEMORY_CONFLICT_DETECTION | Enabled. Set to 0 to pause new conflict generation. Existing replacement filters remain effective. |
| MEMORY_CAPTURE_EXTRACTION | Enabled for explicit structured selections. Set to 0 to pause extraction. |
| MEMORY_DIGEST_WORKER | Enabled. Set to 0 to pause background generation. No schedules exist until a stored user opts in. |
| MEMORY_COLLABORATION | Disabled. Set to 1 with canonical workspace authorization for protected operations. Replica-set transactions required. |

Install server dependencies before launching the web service. New encrypted recovery commands require cryptography. Stable account IDs are assigned during user collection setup. Old password cookies require sign-in again. Credential scopes and workspace grants still apply.

## Verification commands

Run the server suite from the server directory with `.venv/bin/python -m pytest -o addopts= -q`. Integration tests require explicit disposable services and never read production configuration.

Run extension logic tests from the repository root with `node --test clients/chromium/capture.test.mjs`. Native extension smoke lives in `scripts/ui-e2e/capture-extension.mjs`. Run it from that directory with the configured Playwright Chromium. It creates a temporary profile, starts a loopback evidence server and submits a synthetic draft with a synthetic token. It changes no real account.

Check shell syntax with `bash -n scripts/deploy-oci.sh scripts/rollback_deploy.sh` and `zsh -n clients/macos/capture.zsh`. Inspect a deployment dry run before activation.

## Recovery and deployment

Follow [system backup](system-backup.md) for encrypted export, isolated restoration, interruption recovery and account reactivation. Ordinary ZIP exports intentionally omit protected collections. Protect operator archives and their separate passphrases.

Follow [collaboration](collaboration.md) for transaction-capable MongoDB and immutable principal grants. The deploy and rollback paths reject binaries predating the protected protocol. The installed service pre-start check also refuses startup during unfinished recovery.

Use [OCI deployment](deploy-oci.md) only after verification. Before service activation, install the compatibility guard and retain a compatible previous release. A refused downgrade requires selecting a compatible target. Do not clear compatibility or recovery markers to force startup.

## Operational scope

The browser extension requires explicit device pairing and per-origin permission. The macOS shortcut requires the user's chosen key binding and local Keychain permission. Installation is separate from testing source code.

The supported digest channel is in-app delivery. External email or push delivery is not configured. Extraction accepts reviewed structured selections without an external generation provider or unattended transcript collection.

Infrastructure operators remain trusted for Mongo and R2 data. The application enforces access boundaries between users and agents. Private content is not encrypted against the infrastructure operator. Recovery archives are encrypted for storage and transfer.

Service workers cache only the allowlisted shell and static assets. Authenticated APIs, OAuth responses, redirects and private or no-store responses bypass cache. Old private data caches are removed on activation.
