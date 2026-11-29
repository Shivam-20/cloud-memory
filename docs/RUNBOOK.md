### Memory UI deploy topology (corrected 2026-11-28)
- UI runs as `memory-ui.service` on a1-watcher, `/opt/memory`, port 8080, behind local caddy for llmcontext.duckdns.org — NOT on Contabo.
- `/opt/memory` is an installed copy, not a git checkout; it has no git provenance of its own.
- Sync method: tar-over-ssh from the Contabo clone `/root/cloud-memory` (a1 has no rsync), then `pip install -e server` in the service venv, then `systemctl restart memory-ui`.
- **Provenance rule:** record the pinned commit hash of `/root/cloud-memory` at each deploy (currently 0425619) — required for rollback/audit since the synced tree has no git identity.
- Verify after deploy: run `scripts/post_deploy_smoke.sh [BASE_URL]` (added 078c8e1) — covers health, landing 200, no-cache/CSP/frame-ancestors headers, CSS hash, OAuth metadata (200 + no-store + resource field), and /oauth/register POST-only check. Exit 0/1, usable as a deploy gate. Manual checks below remain as fallback if the script itself can"t run:
  - `systemctl is-active memory-ui`; `GET /api/health` → 200 `{"ok":true}`
  - confirm the static CSS hash changed and HTML sends `cache-control: no-cache, must-revalidate`
- Rollout #2 (pending): merge fe/mobile-mast-padding (9bd9592), rebase OAuth branch onto master, single tar-sync + one restart; OAuth merge gated on the refresh-token family-revocation fix + regression test.

- Rollout #3 executed (2026-11-28): DCR hardening @ 0e04bd1, gated entirely by scripts/post_deploy_smoke.sh (11/11 pass)
- Rollback: `scripts/rollback_deploy.sh [HASH]` — exercise-tested and trusted (2026-11-28 window: revert to 0e04bd1 → smoke → redeploy, all green). The script polls /api/health for up to 60s after restart; do not revert to trusting systemd 'active' (2937b75). Tarball perms gotcha from the original version is fixed in-script.
- Deploy: `scripts/deploy.sh [COMMIT] [a1_host]` — the deploy path as of 0425619 (exercise-trusted). Prints the deployed hash for provenance; rollback = same script with the previous hash. Smoke script gates every run; a non-zero exit means the deploy failed verification.
- Logs/retention: journald capped at 100M / 30 days via /etc/systemd/journald.conf.d/retention.conf on a1 (live since 2026-11-28; journal went 1.3G → 84M on application). OAuth failure/lockout events query via `journalctl -u memory-ui | grep 'oauth token lockout'` — key=value format, secret-free. Rollback: delete the drop-in + `systemctl restart systemd-journald`.
