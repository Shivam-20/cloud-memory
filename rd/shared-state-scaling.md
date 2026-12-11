# RD: shared-state-scaling

## Goal
Make API enforcement and operational telemetry consistent across multiple server processes/instances by moving rate-limit state, auth throttles, and metrics out of process-local memory and into the shared Mongo database.

## Scope
In:
- Shared general API rate limiting, preserving per-token/IP identity and configured limit.
- Shared login failure throttling and signup request throttling.
- Shared request/error/duration/dependency/backup metrics used by `/metrics` and `/api/metrics`.
- Atomic Mongo operations, bounded retention/cardinality, and tests proving state is visible across separate store/module instances.
- Document Mongo-unavailable behavior and migration/config implications.
Out:
- Running multiple workers or deploying; operator-controlled.
- SSO, Slack/browser capture, Grafana/Prometheus server setup.
- Moving `creds.db` (it holds Mongo bootstrap credentials).

## Acceptance criteria
- [x] AC1: API limiter quota is atomically enforced across independent limiter instances against the same Mongo database; 429 and `Retry-After` behavior remain. Verified with `test_quota_survives_process_local_state_reset` and the Phase 5 429 test.
- [x] AC2: Login failures/clear and signup attempts/limits are shared across independent auth instances; configured windows/thresholds remain unchanged. Verified with `test_login_throttle_survives_local_state_reset` and signup flow tests.
- [x] AC3: Requests and supported metrics observed by one process appear in scrapes/snapshots from another process, with existing metric names/JSON keys preserved. Identifier route labels retain the legacy `{id}` value. Verified by `test_metrics_are_visible_after_process_local_state_reset` and `test_histogram_path_ids_are_normalized`.
- [x] AC4: Rate-limit/auth throttle state uses required TTL indexes; requests fail closed if index setup fails. Metric labels are normalized to registered route templates, fixed HTTP method/status domains, and bounded auxiliary labels. Metric documents have no TTL index. Verified by TTL-index, setup-failure, and bounded-label tests.
- [x] AC5: Mongo-free behavior remains in-process; shared-state outages fail closed for security throttles while metric writes remain best-effort. Verified by local fallback, limiter 503, auth failure, and metric write-failure tests.

## Constraints & invariants
- Use the existing shared Mongo client/database in `memory_mcp/mongo_db.py`; do not create one client per operation.
- Keep current public API and Prometheus metric names, labels, and response envelopes compatible.
- Keep limiter skip paths and identity rules; login threshold (5 / 15 min) and signup threshold (5 / 15 min) unchanged.
- Mongo operations that enforce quotas must be atomic across processes; do not rely on read-then-write count checks.
- Preserve local development without Mongo. No request path may silently disable protection when configured for hosted Mongo but Mongo is unavailable; fail closed for security throttles/limiting, with a documented operational response.
- Metrics collection must not introduce unbounded request-path labels or unbounded retained documents.

## References
- Shared Mongo client and `StoreUnavailable`: `server/memory_mcp/mongo_db.py` (`get_db`, `ensure_once`).
- Existing API limiter and identity/skip semantics: `server/memory_mcp/rate_limit.py` (`check`, `_identity`, `SKIP_PATHS`).
- Existing login/signup throttles: `server/memory_mcp/web/auth.py` (`login_rate_limited`, `record_login_failure`, `signup_rate_limited`, `record_signup_attempt`).
- Existing metric contract: `server/memory_mcp/metrics.py` (`observe_request`, `snapshot`, `prometheus_text`).
- Middleware/endpoints: `server/memory_mcp/web/app.py` (rate-limit middleware and `/metrics`, `/api/metrics`).
- Regression tests: `server/tests/test_rate_limit.py`, `server/tests/test_auth_hardening.py`, `server/tests/test_signup_flow.py`, `server/tests/test_metrics.py`, `server/tests/test_phase5.py`.
- Mongo atomicity reference: MongoDB single-document writes are atomic; use conditional update/find-and-modify patterns for quota enforcement. MongoDB manual: https://www.mongodb.com/docs/manual/core/write-operations-atomicity/.

## Open questions
- Resolved for implementation: use Mongo-backed state whenever the shared Mongo database is configured; retain in-process behavior only for local/test configurations without Mongo. If Mongo is configured but unavailable, return a fail-closed 503 for requests that need a throttle decision rather than treating the request as unmetered.
- Resolved: shared metrics use atomic `$inc` updates in `http_metrics`; the series key is a hash of a bounded metric kind/label tuple. Metrics writes are best-effort and reads fall back to process-local state if Mongo cannot be read.
- Compatibility note: Mongo-backed API rate limiting uses fixed UTC-aligned 60-second buckets (the original local deque was a rolling 60-second window).
