#!/usr/bin/env bash
# deploy-oci.sh — deploy the memory web UI to the OCI production host.
#
# Agent / operator entrypoint. Full guide: references/deploy-oci.md
#
# Usage:
#   ./scripts/deploy-oci.sh sync         # ship local worktree over SSH (default)
#   ./scripts/deploy-oci.sh setup-git    # one-time: bare repo + post-receive + local remote
#   ./scripts/deploy-oci.sh push         # git push oci HEAD:$MEMORY_OCI_BRANCH
#   ./scripts/deploy-oci.sh status       # health + unit status
#   ./scripts/deploy-oci.sh restart      # restart memory-ui only
#
# Env overrides:
#   MEMORY_OCI_SSH=ubuntu@161.118.181.5
#   MEMORY_OCI_PATH=/opt/memory
#   MEMORY_OCI_GIT=/opt/memory.git
#   MEMORY_OCI_BRANCH=main
#   MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
#   MEMORY_OCI_REMOTE=oci              # local git remote name for push mode

set -euo pipefail

MEMORY_OCI_SSH="${MEMORY_OCI_SSH:-ubuntu@161.118.181.5}"
MEMORY_OCI_PATH="${MEMORY_OCI_PATH:-/opt/memory}"
# Bare repo lives under ubuntu home (no root needed). Override if desired.
MEMORY_OCI_GIT="${MEMORY_OCI_GIT:-/home/ubuntu/memory.git}"
MEMORY_OCI_BRANCH="${MEMORY_OCI_BRANCH:-main}"
MEMORY_PUBLIC_BASE_URL="${MEMORY_PUBLIC_BASE_URL:-https://llmcontext.duckdns.org}"
MEMORY_OCI_REMOTE="${MEMORY_OCI_REMOTE:-oci}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CMD="${1:-sync}"

if [[ -t 1 ]]; then
  C_GREEN=$'\033[32m'; C_CYAN=$'\033[36m'; C_RED=$'\033[31m'; C_RESET=$'\033[0m'
else
  C_GREEN=""; C_CYAN=""; C_RED=""; C_RESET=""
fi
info() { printf "%s→%s %s\n" "$C_CYAN" "$C_RESET" "$*"; }
ok()   { printf "%s✓%s %s\n" "$C_GREEN" "$C_RESET" "$*"; }
die()  { printf "%s✗%s %s\n" "$C_RED" "$C_RESET" "$*" >&2; exit 1; }

ssh_host() {
  ssh -o BatchMode=yes -o ConnectTimeout=15 "$MEMORY_OCI_SSH" "$@"
}

require_ssh() {
  info "Checking SSH $MEMORY_OCI_SSH …"
  ssh_host 'echo ok' >/dev/null || die "SSH failed for $MEMORY_OCI_SSH (use ubuntu@, key auth)."
  ok "SSH ok"
}

remote_reinstall_restart() {
  ssh_host "set -e
    test -x '$MEMORY_OCI_PATH/.venv/bin/pip' || {
      echo 'missing venv at $MEMORY_OCI_PATH/.venv — create it once with python3 -m venv' >&2
      exit 1
    }
    '$MEMORY_OCI_PATH/.venv/bin/pip' install -e '$MEMORY_OCI_PATH/server' -q
    sudo systemctl restart memory-ui.service
    # App cold-start can take a few seconds on the small A1 instance.
    for i in 1 2 3 4 5 6 7 8 9 10; do
      if curl -fsS --max-time 3 http://127.0.0.1:8080/api/health >/tmp/memory-health.json 2>/dev/null; then
        systemctl is-active memory-ui.service
        cat /tmp/memory-health.json
        echo
        exit 0
      fi
      sleep 1
    done
    systemctl is-active memory-ui.service || true
    journalctl -u memory-ui.service -n 30 --no-pager || true
    exit 1
  "
}

cmd_sync() {
  require_ssh
  info "Syncing worktree → $MEMORY_OCI_SSH:$MEMORY_OCI_PATH"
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
  ) | ssh_host "mkdir -p '$MEMORY_OCI_PATH' && cd '$MEMORY_OCI_PATH' && tar xzf -"
  ok "Files synced"
  info "Reinstall package + restart memory-ui"
  remote_reinstall_restart
  cmd_status_public
  ok "Deploy (sync) complete"
}

cmd_setup_git() {
  require_ssh
  info "Installing git + bare repo on host (one-time)"
  ssh_host "set -e
    if ! command -v git >/dev/null 2>&1; then
      sudo apt-get update -qq
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git
    fi
    if [[ ! -d '$MEMORY_OCI_GIT' ]]; then
      git init --bare '$MEMORY_OCI_GIT'
    fi
    echo bare_ok
  "

  info "Writing post-receive hook (branch $MEMORY_OCI_BRANCH → $MEMORY_OCI_PATH)"
  # shellcheck disable=SC2029
  ssh_host "cat > '$MEMORY_OCI_GIT/hooks/post-receive' && chmod +x '$MEMORY_OCI_GIT/hooks/post-receive'" <<EOF
#!/usr/bin/env bash
set -euo pipefail
TARGET="$MEMORY_OCI_PATH"
BRANCH="$MEMORY_OCI_BRANCH"
GIT_DIR="$MEMORY_OCI_GIT"
deployed=0
while read -r _old _new ref; do
  if [[ "\$ref" == "refs/heads/\$BRANCH" ]]; then
    mkdir -p "\$TARGET"
    git --git-dir="\$GIT_DIR" --work-tree="\$TARGET" checkout -f "\$BRANCH"
    if [[ -x "\$TARGET/.venv/bin/pip" ]]; then
      "\$TARGET/.venv/bin/pip" install -e "\$TARGET/server" -q
    fi
    sudo systemctl restart memory-ui.service
    for i in 1 2 3 4 5 6 7 8 9 10; do
      if curl -fsS --max-time 3 http://127.0.0.1:8080/api/health; then
        echo
        deployed=1
        break
      fi
      sleep 1
    done
  fi
done
if [[ "\$deployed" -ne 1 ]]; then
  echo "push ignored or health check failed (only refs/heads/\$BRANCH deploys)" >&2
fi
EOF

  ok "Host bare repo + hook ready ($MEMORY_OCI_GIT → $MEMORY_OCI_PATH, branch $MEMORY_OCI_BRANCH)"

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
  ssh_host 'sudo systemctl restart memory-ui.service && sleep 2 && systemctl is-active memory-ui.service'
  cmd_status_public
}

cmd_status_public() {
  info "Public health $MEMORY_PUBLIC_BASE_URL/api/health"
  if curl -fsS --max-time 15 "${MEMORY_PUBLIC_BASE_URL%/}/api/health"; then
    echo
    ok "Public health ok"
  else
    die "Public health check failed"
  fi
}

cmd_status() {
  require_ssh
  ssh_host "set -e
    echo \"unit=\$(systemctl is-active memory-ui.service 2>/dev/null || echo unknown)\"
    echo -n 'local_health='
    curl -fsS --max-time 10 http://127.0.0.1:8080/api/health || echo FAIL
    echo
    if [[ -d '$MEMORY_OCI_GIT' ]]; then
      echo \"git_bare=$MEMORY_OCI_GIT\"
      git --git-dir='$MEMORY_OCI_GIT' rev-parse --short $MEMORY_OCI_BRANCH 2>/dev/null || true
    else
      echo 'git_bare=absent (use setup-git for push-to-deploy)'
    fi
    ls -la '$MEMORY_OCI_PATH/server/memory_mcp/web/audit.py' 2>/dev/null || true
  "
  cmd_status_public
}

usage() {
  cat <<EOF
Usage: $0 <sync|setup-git|push|status|restart>

  sync       Ship local worktree over SSH (default; includes uncommitted files)
  setup-git  One-time: bare repo + post-receive on host, add local remote '$MEMORY_OCI_REMOTE'
  push       git push $MEMORY_OCI_REMOTE HEAD:$MEMORY_OCI_BRANCH (hook deploys)
  status     Host unit + health + public health
  restart    Restart memory-ui only

See references/deploy-oci.md
EOF
}

case "$CMD" in
  sync)      cmd_sync ;;
  setup-git) cmd_setup_git ;;
  push)      cmd_push ;;
  status)    cmd_status ;;
  restart)   cmd_restart ;;
  -h|--help|help) usage ;;
  *) usage; die "Unknown command: $CMD" ;;
esac
