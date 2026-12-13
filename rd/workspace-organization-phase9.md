# RD: Workspace organization — Phase 9 migration and rollout

Live cutover is **not executed on this branch**. This is the operator runbook.

## Sequence
1. Backup Mongo + R2. `memory repair --dry-run`.
2. Deploy Phases 0–8 with all org flags **off** (Legacy).
3. `MEMORY_ORG_DUAL_WRITE=1` (Shadow). Watch mismatch metrics.
4. `memory migrate-organization --dry-run [--mapping]` → review collisions and plan hash.
5. Operator approves hash. `memory migrate-organization --apply --plan-hash <hash> [--mapping]`.
6. `--resume` / `--verify` as needed. Confirm `repair` and R2 ETags unchanged.
7. `MEMORY_ORG_CANONICAL_READ=1` after shadow parity is zero.
8. Enable `MEMORY_ORG_API`, `MEMORY_ORG_AUTH`, then `MEMORY_ORG_UI`.
9. Post-cutover: counts, ACL parity, `/api/organization` bootstrap, admin diagnostics.

## Rollback
Set canonical read back to Legacy. Keep dual-write on so canonical fields stay fresh. Initial migration does not rewrite R2 or raw `project`/`tags`, so no data restore is required.
