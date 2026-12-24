#!/usr/bin/env bash
# Deploy the memory UI to a1-watcher from origin/master (or a pinned commit).
# Usage: ./deploy.sh [COMMIT] [a1_host]
#   COMMIT   — git hash/tag to deploy (default: origin/master after fetch).
#   a1_host  — SSH host of the a1-watcher box (default root@100.78.111.76).
#
# Flow: fetch -> resolve commit -> tar-sync to /opt/memory -> pip install ->
# restart memory-ui (wait for bind) -> gate on post_deploy_smoke.sh.
# This is the single documented deploy path (docs/RUNBOOK.md); no hand-run
# tar flags. Exits non-zero if any step or the smoke gate fails.
set -eu

COMMIT="${1:-origin/master}"
A1="${2:-root@100.78.111.76}"
REPO_DIR="${REPO_DIR:-/root/cloud-memory}"
APP_DIR="${APP_DIR:-/opt/memory}"

say()  { printf '%s\n' "$*"; }
die()  { printf 'DEPLOY FAILED: %s\n' "$*" >&2; exit 1; }

GUARD="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/server/memory_mcp/release_guard.py"
cd "$REPO_DIR"
git fetch origin master --quiet
if [ "$COMMIT" = "origin/master" ]; then
  COMMIT="origin/master"
fi
git cat-file -e "$COMMIT^{commit}" 2>/dev/null || die "commit $COMMIT not found in $REPO_DIR"
if [ "$COMMIT" != "origin/master" ]; then
  git merge-base --is-ancestor "$COMMIT" origin/master || die "$COMMIT is not an ancestor of origin/master (deploy only ancestors of master)"
fi
say "=== deploy target: $(git log --oneline -1 "$COMMIT") ==="

# Detached temp checkout. mktemp defaults to 700; the tarball would carry that
# onto $APP_DIR and break the service user (bit 2026-11-28) — force 755.
WORK=$(mktemp -d)
chmod 755 "$WORK"
trap 'rm -rf "$WORK"' EXIT
git archive "$COMMIT" | tar -x -C "$WORK" || die "checkout of $COMMIT failed"

python3 -I "$GUARD" "$WORK" || die "release is not privacy compatible"
say "=== syncing to $A1:$APP_DIR ==="
tar czf - -C "$WORK" . | ssh "$A1" "cd $APP_DIR && tar xzf -" || die "tar-sync failed"

say "=== reinstall + restart ==="
ssh "$A1" "cd $APP_DIR && .venv/bin/pip install -q -e server >/dev/null 2>&1; systemctl restart memory-ui && for i in \$(seq 1 30); do sleep 2; curl -sf -o /dev/null http://127.0.0.1:8080/api/health && exit 0; done; echo app-never-bound; journalctl -u memory-ui -n 5 --no-pager; exit 1" \
  || die "restart failed (app did not bind within 60s)"

say "=== smoke gate ==="
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ -x "$SCRIPT_DIR/post_deploy_smoke.sh" ]; then
  "$SCRIPT_DIR/post_deploy_smoke.sh" || die "smoke gate failed after deploy"
else
  die "post_deploy_smoke.sh not found next to this script — run it manually before declaring success"
fi

say "=== DEPLOY OK: live build now $(git rev-parse --short "$COMMIT") (record this hash as deploy provenance) ==="
