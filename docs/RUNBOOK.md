### Memory UI deploy topology (corrected 2026-11-28)
- UI runs as `memory-ui.service` on a1-watcher, `/opt/memory`, port 8080, behind local caddy for llmcontext.duckdns.org — NOT on Contabo.
- `/opt/memory` is an installed copy, not a git checkout; it has no git provenance of its own.
- Sync method: tar-over-ssh from the Contabo clone `/root/cloud-memory` (a1 has no rsync), then `pip install -e server` in the service venv, then `systemctl restart memory-ui`.
- **Provenance rule:** record the pinned commit hash of `/root/cloud-memory` at each deploy (currently 591d5b9) — required for rollback/audit since the synced tree has no git identity.
- Verify after deploy: run `scripts/post_deploy_smoke.sh [BASE_URL]` (added 078c8e1) — covers health, landing 200, no-cache/CSP/frame-ancestors headers, CSS hash, OAuth metadata (200 + no-store + resource field), and /oauth/register POST-only check. Exit 0/1, usable as a deploy gate. Manual checks below remain as fallback if the script itself can"t run:
  - `systemctl is-active memory-ui`; `GET /api/health` → 200 `{"ok":true}`
  - confirm the static CSS hash changed and HTML sends `cache-control: no-cache, must-revalidate`
- Rollout #2 (pending): merge fe/mobile-mast-padding (9bd9592), rebase OAuth branch onto master, single tar-sync + one restart; OAuth merge gated on the refresh-token family-revocation fix + regression test.

- Rollout #2 executed 2026-11-28: shipped master @ 591d5b9 (OAuth + family-revocation + padding) in a single tar-sync + restart. Note: OAuth endpoints are new in prod as of this deploy — smoke list now includes /.well-known/oauth-protected-resource (200 + no-store) and /oauth/register (POST-only behind caddy TLS).
