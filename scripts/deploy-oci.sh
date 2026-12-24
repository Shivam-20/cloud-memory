#!/usr/bin/env bash
# deploy-oci.sh — deploy the memory web UI to the OCI production host.
#
# Agent / operator entrypoint. Full guide: references/deploy-oci.md
#
# Usage:
#   ./scripts/deploy-oci.sh sync         # stage local worktree as a release (default)
#   ./scripts/deploy-oci.sh setup-git    # one-time: bare repo + post-receive + local remote
#   ./scripts/deploy-oci.sh push         # git push oci HEAD:$MEMORY_OCI_BRANCH (hook stages)
#   ./scripts/deploy-oci.sh status       # readiness + unit status
#   ./scripts/deploy-oci.sh restart      # restart memory-ui only
#   ./scripts/deploy-oci.sh host-release <dir> [token-file]   # internal: run on the host
#
# Env overrides:
#   MEMORY_OCI_SSH=ubuntu@100.78.111.76   (a1-watcher over Tailscale; public :22 is REJECT)
#   MEMORY_OCI_PATH=/opt/memory
#   MEMORY_OCI_RELEASES=/opt/memory-releases
#   MEMORY_OCI_CURRENT=/opt/memory/current
#   MEMORY_OCI_GIT=/opt/memory.git
#   MEMORY_OCI_BRANCH=main
#   MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
#   MEMORY_OCI_REMOTE=oci              # local git remote name for push mode
#   MEMORY_DEPLOY_DRY_RUN=1            # print release path + commands, touch nothing
#   MEMORY_DEPLOY_SMOKE_TOKEN=<tok>    # temp token for post-deploy CRUD smoke (read+write+delete)

set -euo pipefail

MEMORY_OCI_SSH="${MEMORY_OCI_SSH:-ubuntu@100.78.111.76}"
MEMORY_OCI_PATH="${MEMORY_OCI_PATH:-/opt/memory}"
MEMORY_OCI_RELEASES="${MEMORY_OCI_RELEASES:-/opt/memory-releases}"
# Stable service path: a symlink the systemd unit must use (see deploy guide).
MEMORY_OCI_CURRENT="${MEMORY_OCI_CURRENT:-$MEMORY_OCI_PATH/current}"
# Bare repo lives under ubuntu home (no root needed). Override if desired.
MEMORY_OCI_GIT="${MEMORY_OCI_GIT:-/home/ubuntu/memory.git}"
MEMORY_OCI_BRANCH="${MEMORY_OCI_BRANCH:-main}"
MEMORY_PUBLIC_BASE_URL="${MEMORY_PUBLIC_BASE_URL:-https://llmcontext.duckdns.org}"
MEMORY_OCI_REMOTE="${MEMORY_OCI_REMOTE:-oci}"
MEMORY_DEPLOY_DRY_RUN="${MEMORY_DEPLOY_DRY_RUN:-0}"
MEMORY_LOCAL_BASE_URL="${MEMORY_LOCAL_BASE_URL:-http://127.0.0.1:8080}"
MEMORY_DEPLOY_UNIT="${MEMORY_DEPLOY_UNIT:-memory-ui.service}"
RELEASE_ID="${MEMORY_RELEASE_ID:-$(date -u +%Y%m%d-%H%M%S)}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CMD="${1:-sync}"

if [[ -t 1 ]]; then
  C_GREEN=$'\033[32m'; C_CYAN=$'\033[36m'; C_RED=$'\033[31m'; C_RESET=$'\033[0m'
else
  C_GREEN=""; C_CYAN=""; C_RED=""; C_RESET=""
fi
info() { printf "%s→%s %s\n" "$C_CYAN" "$C_RESET" "$*"; }
ok()   { printf "%s✓%s %s\n" "$C_GREEN" "$C_RESET" "$*"; }
warn() { printf "%s!%s %s\n" "$C_RED" "$C_RESET" "$*" >&2; }
die()  { printf "%s✗%s %s\n" "$C_RED" "$C_RESET" "$*" >&2; exit 1; }

dry_run() { [[ "$MEMORY_DEPLOY_DRY_RUN" == "1" ]]; }

run_maybe() {
  if dry_run; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

ssh_host() {
  ssh -o BatchMode=yes -o ConnectTimeout=15 "$MEMORY_OCI_SSH" "$@"
}

remote_run() {
  # remote_run <remote command string>
  if dry_run; then
    printf '[dry-run] ssh %s %q\n' "$MEMORY_OCI_SSH" "$1"
  else
    ssh_host "$1"
  fi
}

remote_stream() {
  # stdin is piped to the remote command string
  if dry_run; then
    cat >/dev/null
    printf '[dry-run] <stream> | ssh %s %q\n' "$MEMORY_OCI_SSH" "$1"
  else
    ssh_host "$1"
  fi
}

require_ssh() {
  if dry_run; then
    info "[dry-run] skipping SSH check for $MEMORY_OCI_SSH"
    return 0
  fi
  info "Checking SSH $MEMORY_OCI_SSH …"
  ssh_host 'echo ok' >/dev/null || die "SSH failed for $MEMORY_OCI_SSH (use ubuntu@, key auth)."
  ok "SSH ok"
}

# ── host-side staged release ───────────────────────────────────────────────
# One release dir per deploy: code + its own venv. The service must run from
# $MEMORY_OCI_CURRENT (a symlink) so activation/rollback is an atomic rename.

unit_uses_current() {
  local unit_text
  unit_text="$(systemctl cat "$MEMORY_DEPLOY_UNIT" 2>/dev/null || true)"
  [[ -z "$unit_text" || "$unit_text" == *"$MEMORY_OCI_CURRENT"* ]]
}

wait_ready() {
  if dry_run; then
    printf '[dry-run] poll %s/api/ready until 200\n' "$MEMORY_LOCAL_BASE_URL"
    return 0
  fi
  local i
  for i in $(seq 1 20); do
    if curl -fsS --max-time 3 "$MEMORY_LOCAL_BASE_URL/api/ready" >/tmp/memory-ready.json 2>/dev/null; then
      cat /tmp/memory-ready.json
      echo
      return 0
    fi
    sleep 1
  done
  systemctl is-active "$MEMORY_DEPLOY_UNIT" || true
  journalctl -u "$MEMORY_DEPLOY_UNIT" -n 30 --no-pager || true
  return 1
}

deploy_smoke() {
  # deploy_smoke <release> [token-file] — authenticated store/get/delete probe.
  local release="$1" token_file="${2:-}" token="" id=""
  if [[ -n "$token_file" && -r "$token_file" ]]; then
    token="$(<"$token_file")"
    rm -f "$token_file"
  fi
  token="${token:-${MEMORY_DEPLOY_SMOKE_TOKEN:-}}"
  if [[ -z "$token" ]]; then
    warn "no smoke token (MEMORY_DEPLOY_SMOKE_TOKEN) — skipping authenticated CRUD probe"
    return 0
  fi
  local base="$MEMORY_LOCAL_BASE_URL"
  if dry_run; then
    printf '[dry-run] curl -X POST %s/api/memories (Bearer ***) ; GET ; DELETE\n' "$base"
    return 0
  fi
  id="$(curl -fsS -X POST "$base/api/memories" \
        -H "Authorization: Bearer $token" \
        -H 'Content-Type: application/json' \
        -d "{\"title\":\"deploy smoke\",\"content\":\"release $release\"}" \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["memory"]["id"])')" || return 1
  curl -fsS "$base/api/memories/$id" -H "Authorization: Bearer $token" >/dev/null || return 1
  curl -fsS -X DELETE "$base/api/memories/$id" -H "Authorization: Bearer $token" >/dev/null || return 1
}

activate_release() {
  local release="$1" current="$MEMORY_OCI_CURRENT"
  if dry_run; then
    printf '[dry-run] mkdir -p %s\n' "$(dirname "$current")"
    printf '[dry-run] ln -sfn %s %s.next\n' "$release" "$current"
    printf '[dry-run] mv -Tf %s.next %s\n' "$current" "$current"
    return 0
  fi
  # Check with the deploying script's guard, never the rollback target's.
  python3 -I "$REPO_ROOT/server/memory_mcp/release_guard.py" "$release" || return 1
  mkdir -p "$(dirname "$current")"
  ln -sfn "$release" "$current.next" || return 1
  mv -Tf "$current.next" "$current"
}

rollback_to() {
  local previous="$1" current="$MEMORY_OCI_CURRENT"
  if [[ -z "$previous" || ! -d "$previous" ]]; then
    warn "no previous release to roll back to"
    return 1
  fi
  warn "rolling back $current → $previous"
  activate_release "$previous" || return 1
  run_maybe sudo systemctl restart "$MEMORY_DEPLOY_UNIT"
  wait_ready
}

install_release_guard() {
  # Service-owned configuration is outside release directories. Older hook
  # versions or a manual symlink switch cannot start an incompatible package.
  local current="$MEMORY_OCI_CURRENT" unit="$MEMORY_DEPLOY_UNIT"
  [[ "$current" =~ ^/[a-zA-Z0-9_./-]+$ && "$current" != *"/../"* ]] \
    || die "unsafe systemd service path"
  [[ "$unit" =~ ^[a-zA-Z0-9_-]+[.]service$ ]] || die "unsafe systemd service name"
  local dir="/etc/systemd/system/$unit.d"
  local guard="$dir/memory-release-guard.py"
  local pre="ExecStartPre=$current/.venv/bin/python -I $guard $current --startup"
  if dry_run; then
    printf '[dry-run] install %s/20-memory-release-guard.conf with %s\n' "$dir" "$pre"
    return 0
  fi
  sudo install -d -m 0755 "$dir"
  sudo install -m 0644 "$REPO_ROOT/server/memory_mcp/release_guard.py" "$guard.next"
  sudo mv -f "$guard.next" "$guard"
  printf '[Service]\n%s\n' "$pre" | sudo tee "$dir/20-memory-release-guard.conf.next" >/dev/null
  sudo mv -f "$dir/20-memory-release-guard.conf.next" "$dir/20-memory-release-guard.conf"
  sudo systemctl daemon-reload
}

cmd_host_release() {
  local release="${1:?usage: host-release <release-dir> [token-file]}"
  local token_file="${2:-}"
  [[ -f "$release/server/memory_mcp/__init__.py" ]] \
    || die "release missing server/ tree: $release"

  if ! unit_uses_current; then
    die "$MEMORY_DEPLOY_UNIT does not reference $MEMORY_OCI_CURRENT — update the unit to run from the 'current' symlink before using staged deploys (set MEMORY_DEPLOY_ALLOW_UNMIGRATED_UNIT=1 to bypass at your own risk)"
  fi

  local previous=""
  if [[ -L "$MEMORY_OCI_CURRENT" ]]; then
    previous="$(readlink -f "$MEMORY_OCI_CURRENT" || true)"
  fi

  run_maybe python3 -I "$REPO_ROOT/server/memory_mcp/release_guard.py" "$release"
  info "Installing release venv ($release/.venv)"
  if [[ ! -x "$release/.venv/bin/pip" ]]; then
    run_maybe python3 -m venv "$release/.venv"
  fi
  run_maybe "$release/.venv/bin/pip" install -q "$release/server"

  info "Preflight import"
  run_maybe "$release/.venv/bin/python" -c "from memory_mcp.web.app import app"

  install_release_guard
  info "Activating $MEMORY_OCI_CURRENT → $release"
  activate_release "$release"

  info "Restarting $MEMORY_DEPLOY_UNIT"
  run_maybe sudo systemctl restart "$MEMORY_DEPLOY_UNIT"

  if ! wait_ready; then
    rollback_to "$previous" || true
    die "readiness failed for $release"
  fi
  if ! deploy_smoke "$release" "$token_file"; then
    rollback_to "$previous" || true
    die "CRUD smoke failed for $release"
  fi
  ok "Release $release is live"
}

# ── local commands ─────────────────────────────────────────────────────────

remote_host_release() {
  # remote_host_release <release> [token-file]
  local release="$1" token_file="${2:-}"
  remote_run "set -e
    test -x '$release/scripts/deploy-oci.sh' || { echo 'release missing deploy script: $release' >&2; exit 1; }
    if [ -f '$MEMORY_OCI_CURRENT/server/memory_mcp/release_guard.py' ]; then
      python3 -I '$MEMORY_OCI_CURRENT/server/memory_mcp/release_guard.py' '$release'
    fi
    MEMORY_OCI_PATH='$MEMORY_OCI_PATH' \
    MEMORY_OCI_RELEASES='$MEMORY_OCI_RELEASES' \
    MEMORY_OCI_CURRENT='$MEMORY_OCI_CURRENT' \
    MEMORY_DEPLOY_UNIT='$MEMORY_DEPLOY_UNIT' \
    '$release/scripts/deploy-oci.sh' host-release '$release'${token_file:+ '$token_file'}"
}

stage_token() {
  # Echoes the remote token path (or nothing). Token never appears in argv.
  local file="$MEMORY_OCI_RELEASES/.deploy-token-$RELEASE_ID"
  if [[ -z "${MEMORY_DEPLOY_SMOKE_TOKEN:-}" ]]; then
    return 0
  fi
  printf '%s' "$MEMORY_DEPLOY_SMOKE_TOKEN" \
    | remote_stream "umask 077 && cat > '$file'"
  printf '%s' "$file"
}

cmd_sync() {
  local rel="$MEMORY_OCI_RELEASES/$RELEASE_ID"
  local token_file=""
  require_ssh
  info "Staging worktree → $MEMORY_OCI_SSH:$rel"
  # Portable tar over SSH (host may not have rsync).
  (
    cd "$REPO_ROOT"
    tar czf - \
      --exclude='.venv' \
      --exclude='.git' \
      --exclude='__pycache__' \
      --exclude='*.pyc' \
      --exclude='.env' \
      --exclude='memory_mcp.egg-info' \
      --exclude='.DS_Store' \
      --exclude='._*' \
      --exclude='.zcode' \
      --exclude='.kilo' \
      --exclude='.vscode' \
      --exclude='.cursor' \
      --exclude='.omo' \
      --exclude='.wrangler' \
      --exclude='node_modules' \
      .
  ) | remote_stream "set -e; mkdir -p '$rel' && tar xzf - -C '$rel'"
  ok "Files staged"
  token_file="$(stage_token)"
  info "Installing + activating release"
  remote_host_release "$rel" "$token_file"
  cmd_status_public
  ok "Deploy (sync) complete"
}

cmd_setup_git() {
  require_ssh
  info "Installing git + bare repo on host (one-time)"
  remote_run "set -e
    if ! command -v git >/dev/null 2>&1; then
      sudo apt-get update -qq
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git
    fi
    if [[ ! -d '$MEMORY_OCI_GIT' ]]; then
      git init --bare '$MEMORY_OCI_GIT'
    fi
    mkdir -p '$MEMORY_OCI_RELEASES'
    echo bare_ok
  "

  info "Writing post-receive hook (branch $MEMORY_OCI_BRANCH → staged releases)"
  # shellcheck disable=SC2029
  remote_run "cat > '$MEMORY_OCI_GIT/hooks/post-receive' && chmod +x '$MEMORY_OCI_GIT/hooks/post-receive'" <<EOF2
#!/usr/bin/env bash
set -euo pipefail
GIT_DIR="$MEMORY_OCI_GIT"
RELEASES="$MEMORY_OCI_RELEASES"
CURRENT="$MEMORY_OCI_CURRENT"
BRANCH="$MEMORY_OCI_BRANCH"
DEPLOY_UNIT="$MEMORY_DEPLOY_UNIT"
deployed=0
while read -r _old _new ref; do
  if [[ "\$ref" == "refs/heads/\$BRANCH" ]]; then
    release="\$RELEASES/\$(date -u +%Y%m%d-%H%M%S)-\${_new:0:12}"
    mkdir -p "\$release"
    git --git-dir="\$GIT_DIR" archive "\$_new" | tar -x -C "\$release"
    if [[ ! -x "\$release/scripts/deploy-oci.sh" ]]; then
      echo "release \$release missing scripts/deploy-oci.sh" >&2
      exit 1
    fi
    if [[ -f "\$CURRENT/server/memory_mcp/release_guard.py" ]]; then
      python3 -I "\$CURRENT/server/memory_mcp/release_guard.py" "\$release"
    fi
    MEMORY_OCI_PATH="$MEMORY_OCI_PATH" \
    MEMORY_OCI_RELEASES="\$RELEASES" \
    MEMORY_OCI_CURRENT="\$CURRENT" \
    MEMORY_DEPLOY_UNIT="\$DEPLOY_UNIT" \
    "\$release/scripts/deploy-oci.sh" host-release "\$release"
    deployed=1
  fi
done
if [[ "\$deployed" -ne 1 ]]; then
  echo "push ignored (only refs/heads/\$BRANCH stages a release)" >&2
fi
EOF2

  ok "Host bare repo + hook ready ($MEMORY_OCI_GIT → $MEMORY_OCI_RELEASES, branch $MEMORY_OCI_BRANCH)"

  if dry_run; then
    printf '[dry-run] git remote add/update %s → %s:%s\n' "$MEMORY_OCI_REMOTE" "$MEMORY_OCI_SSH" "$MEMORY_OCI_GIT"
    printf '[dry-run] git push -u %s HEAD:%s   (only if worktree is clean)\n' "$MEMORY_OCI_REMOTE" "$MEMORY_OCI_BRANCH"
    return 0
  fi

  (
    cd "$REPO_ROOT"
    url="${MEMORY_OCI_SSH}:${MEMORY_OCI_GIT}"
    if git remote get-url "$MEMORY_OCI_REMOTE" >/dev/null 2>&1; then
      git remote set-url "$MEMORY_OCI_REMOTE" "$url"
      ok "Updated git remote '$MEMORY_OCI_REMOTE' → $url"
    else
      git remote add "$MEMORY_OCI_REMOTE" "$url"
      ok "Added git remote '$MEMORY_OCI_REMOTE' → $url"
    fi
  )

  (
    cd "$REPO_ROOT"
    if [[ -n "$(git status --porcelain)" ]]; then
      info "Worktree is dirty — not auto-pushing (would omit uncommitted files)."
      info "Ship live code now with:  ./scripts/deploy-oci.sh sync"
      info "After you commit:         ./scripts/deploy-oci.sh push"
    else
      info "Pushing HEAD → $MEMORY_OCI_BRANCH (deploys via hook)"
      git push -u "$MEMORY_OCI_REMOTE" "HEAD:${MEMORY_OCI_BRANCH}"
      cmd_status_public
    fi
  )
  ok "setup-git complete"
  info "Later deploys: ./scripts/deploy-oci.sh push   (or sync for dirty trees)"
}

cmd_push() {
  require_ssh
  if dry_run; then
    printf '[dry-run] git push %s HEAD:%s   (post-receive stages a release)\n' "$MEMORY_OCI_REMOTE" "$MEMORY_OCI_BRANCH"
    cmd_status_public
    return 0
  fi
  (
    cd "$REPO_ROOT"
    git remote get-url "$MEMORY_OCI_REMOTE" >/dev/null 2>&1 \
      || die "git remote '$MEMORY_OCI_REMOTE' missing — run: ./scripts/deploy-oci.sh setup-git"
    if [[ -n "$(git status --porcelain)" ]]; then
      info "Warning: worktree is dirty. Only committed files will deploy via git push."
      info "Use './scripts/deploy-oci.sh sync' to ship uncommitted changes."
    fi
    info "git push $MEMORY_OCI_REMOTE HEAD:$MEMORY_OCI_BRANCH"
    git push "$MEMORY_OCI_REMOTE" "HEAD:${MEMORY_OCI_BRANCH}"
  )
  cmd_status_public
  ok "Deploy (git push) complete"
}

cmd_restart() {
  require_ssh
  remote_run "sudo systemctl restart $MEMORY_DEPLOY_UNIT && sleep 2 && systemctl is-active $MEMORY_DEPLOY_UNIT"
  cmd_status_public
}

cmd_status_public() {
  info "Public readiness $MEMORY_PUBLIC_BASE_URL/api/ready"
  if dry_run; then
    printf '[dry-run] curl -fsS %s/api/ready\n' "${MEMORY_PUBLIC_BASE_URL%/}"
    return 0
  fi
  local body
  if body="$(curl -fsS --max-time 15 "${MEMORY_PUBLIC_BASE_URL%/}/api/ready")"; then
    printf '%s\n' "$body"
    ok "Public readiness ok"
  elif [[ "$body" == *'"ok": false'* || "$body" == *'"ok":false'* ]]; then
    die "Public readiness failed: $body"
  else
    die "Public readiness check failed"
  fi
}

cmd_status() {
  require_ssh
  remote_run "set -e
    echo \"unit=\$(systemctl is-active $MEMORY_DEPLOY_UNIT 2>/dev/null || echo unknown)\"
    echo -n 'local_ready='
    curl -fsS --max-time 10 '$MEMORY_LOCAL_BASE_URL/api/ready' || echo FAIL
    echo
    echo \"current=\$(readlink -f '$MEMORY_OCI_CURRENT' 2>/dev/null || echo none)\"
    if [[ -d '$MEMORY_OCI_GIT' ]]; then
      echo \"git_bare=$MEMORY_OCI_GIT\"
      git --git-dir='$MEMORY_OCI_GIT' rev-parse --short $MEMORY_OCI_BRANCH 2>/dev/null || true
    else
      echo 'git_bare=absent (use setup-git for push-to-deploy)'
    fi
  "
  cmd_status_public
}

usage() {
  cat <<EOF
Usage: $0 <sync|setup-git|push|status|restart|host-release>

  sync       Stage local worktree as a release and activate it (default)
  setup-git  One-time: bare repo + post-receive on host, add local remote '$MEMORY_OCI_REMOTE'
  push       git push $MEMORY_OCI_REMOTE HEAD:$MEMORY_OCI_BRANCH (hook stages a release)
  status     Host unit + readiness + public readiness
  restart    Restart $MEMORY_DEPLOY_UNIT only

  host-release <dir> [token-file]   internal: install/activate a staged release on the host

Dry run: MEMORY_DEPLOY_DRY_RUN=1 $0 sync   (prints release path + commands, touches nothing)

See references/deploy-oci.md
EOF
}

case "$CMD" in
  sync)         cmd_sync ;;
  setup-git)    cmd_setup_git ;;
  push)         cmd_push ;;
  status)       cmd_status ;;
  restart)      cmd_restart ;;
  host-release) cmd_host_release "${2:-}" "${3:-}" ;;
  -h|--help|help) usage ;;
  *) usage; die "Unknown command: $CMD" ;;
esac
