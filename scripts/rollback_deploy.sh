#!/usr/bin/env bash
# Roll back the memory UI deploy on a1-watcher to a known-good commit.
# Usage: ./rollback_deploy.sh <GOOD_COMMIT> [a1_host]
#   GOOD_COMMIT — a git hash/tag reachable from origin/master to redeploy.
#   a1_host     — SSH host of the a1-watcher box (default root@100.78.111.76).
#
# Flow: sync <GOOD_COMMIT> from the Contabo clone to /opt/memory (same path as
# a normal deploy) -> pip install -> restart memory-ui -> gate on the smoke
# script. Exits non-zero if any step or the smoke gate fails.
set -eu

GOOD="${1:?usage: rollback_deploy.sh <GOOD_COMMIT> [a1_host]}"
A1="${2:-root@100.78.111.76}"
REPO_DIR="${REPO_DIR:-/root/cloud-memory}"
APP_DIR="${APP_DIR:-/opt/memory}"

say()  { printf '%s\n' "$*"; }
die()  { printf 'ROLLBACK FAILED: %s\n' "$*" >&2; exit 1; }

GUARD="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/server/memory_mcp/release_guard.py"
cd "$REPO_DIR"
git fetch origin master --quiet
git cat-file -e "$GOOD^{commit}" 2>/dev/null || die "commit $GOOD not found in $REPO_DIR"
git merge-base --is-ancestor "$GOOD" origin/master || die "$GOOD is not an ancestor of origin/master"
say "=== rollback target: $(git log --oneline -1 "$GOOD") ==="

# Work in a detached temp checkout so the branch checkout stays untouched.
WORK=$(mktemp -d)
chmod 755 "$WORK"  # mktemp defaults to 700; tar would carry that onto $APP_DIR and break the ubuntu service user (bit 2026-11-28)
trap 'rm -rf "$WORK"' EXIT
git archive "$GOOD" | tar -x -C "$WORK" || die "checkout of $GOOD failed"
python3 -I "$GUARD" "$WORK" || die "release is not privacy compatible"
say "=== syncing $GOOD to $A1:$APP_DIR ==="

tar czf - -C "$WORK" . | ssh "$A1" "cd $APP_DIR && tar xzf -" || die "tar-sync failed"
say "=== reinstall + restart ==="
ssh "$A1" "cd $APP_DIR && .venv/bin/pip install -q -e server >/dev/null 2>&1; systemctl restart memory-ui && for i in \$(seq 1 30); do sleep 2; curl -sf -o /dev/null http://127.0.0.1:8080/api/health && exit 0; done; echo app-never-bound; journalctl -u memory-ui -n 5 --no-pager; exit 1" \
  || die "restart failed (app did not bind within 60s)"

say "=== smoke gate ==="
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ -x "$SCRIPT_DIR/post_deploy_smoke.sh" ]; then
  "$SCRIPT_DIR/post_deploy_smoke.sh" || die "smoke gate failed after rollback"
else
  die "post_deploy_smoke.sh not found next to this script — run it manually before declaring success"
fi

say "=== ROLLBACK OK: live build now $GOOD (verify hash in next deploy record) ==="
