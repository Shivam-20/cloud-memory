- Ops: a1 journald retention set to 100M/30d for durable OAuth failure/lockout logs (config-only, no app change); durable path proven live (3 invalid_grant probe events landed in journald, probe client revoked after)

## [Unreleased] — Rollout #5 (master @ 0425619)
- Added scripts/deploy.sh — one-command deploy: fetch → resolve pinned commit (ancestor-of-master only; rollback via hash) → tar-sync → pip install → restart with 60s bind-wait → smoke-gated (11/11 PASS on first run; includes the staging-perms fix)
- deploy.sh exercise-trusted on this window (same standard as rollback_deploy.sh)
- Note: the parked CI trigger-fix commit (62bb73e) was moved to branch parked/ci-trigger and master rebuilt clean — CI still blocked on GitHub token workflow scope

## [Unreleased] — Rollout #4 (master @ cd6d778)
- Deployed: token-endpoint lockout — 10 consecutive invalid-grant attempts from one (IP, client_id) pair → 10-min lockout with 429 + Retry-After; failures logged (IP + client_id only); authorize/consent path never blocked; success resets counter
- Rollback script declared trusted: first end-to-end exercise passed (revert to 0e04bd1 → smoke 11/11 → redeploy → smoke 11/11); readiness bug fixed during exercise (2937b75) — script now polls /api/health up to 60s instead of trusting systemd active
- Verified: pytest 455 passed / 12 skipped pre-merge on ef47622; deploy + rollback both smoke-gated (11/11)

## [Unreleased] — Rollout #3 (master @ 0e04bd1)
- Deployed: DCR hardening — POST /oauth/register 429s now send Retry-After: 60 with IP-only logging; stale-client sweep (clients ≥30d with zero tokens issued and no consent records, deleted transactionally after registrations)
- Verified: pytest 452 passed / 12 skipped on aae59c6 (incl. Retry-After + sweep regression tests); security re-review + deviation bless on record (kept master's stricter 10-req/60s cap in place of the drafted 10/hour); deploy gated by scripts/post_deploy_smoke.sh — 11/11 pass, first window with no manual checks
- Security ledger now clear of open items

- scripts/post_deploy_smoke.sh added (078c8e1) — one-command post-deploy verification, validated against prod (11/11 pass @ 591d5b9)

## [Unreleased] — Rollout #2 (master @ 591d5b9)
- Deployed: OAuth 2.1 sign-in now live in prod (PR #8 line, first time on a1), refresh-token family-revocation fix (be/refresh-family-revocation @ 591d5b9), mobile masthead padding fix (9bd9592 / master 0d3b190)
- Verified: pytest 451 passed / 12 skipped on master+591d5b9 (incl. regression test_refresh_replay_revokes_whole_family); smoke: health 200, /.well-known/oauth-protected-resource 200 + no-store (RFC 9728), POST /oauth/register 400 / GET 405 behind caddy TLS, CSS hash eb606a5d6d → 6996c91d75, no-cache HTML headers
- FE/QA/security sign-offs recorded; security ledger open item: DCR rate-limit + stale-client-sweep (low priority)

## [Unreleased] — Rollout #1 (master @ 1659aa8)
- Deployed: masthead fix (926887d), header/tab alignment (1659aa8), PWA shell cache v4, landing-gating hardening
- Verified: pytest 450 passed / 12 skipped (expected skips); live health 200; CSP + frame-ancestors 'none' + no-cache headers confirmed on https://llmcontext.duckdns.org
- FE + QA + security sign-off recorded; known cosmetic: 4px mobile masthead padding delta, fix prepped as fe/mobile-mast-padding (9bd9592), rides rollout #2
