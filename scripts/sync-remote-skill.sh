#!/usr/bin/env bash
# sync-remote-skill.sh — build the remote-memory (HTTP) skill and install it
# into every detected LLM tool's global skills directory.
#
# Source of truth (first match wins):
#   1. Local Python: memory_mcp.web.api_guide.build_skill_prompt  (preferred)
#   2. Live host:    $MEMORY_API_BASE/api/skill-prompt?format=text
#
# Usage:
#   ./scripts/sync-remote-skill.sh              # install/update all detected tools
#   ./scripts/sync-remote-skill.sh --list       # show destinations only
#   ./scripts/sync-remote-skill.sh --dry-run    # show writes, change nothing
#   ./scripts/sync-remote-skill.sh --from-remote  # force fetch skill-prompt from host
#   ./scripts/sync-remote-skill.sh --only grok --only claude
#   ./scripts/sync-remote-skill.sh --also-memory  # also overwrite legacy "memory" skill name
#
# Env:
#   MEMORY_API_BASE   default https://llmcontext.duckdns.org
#   MEMORY_API_TOKEN  optional (not required to install the skill file)
#
# Requires bash >= 4 (associative arrays). On macOS with system bash 3.2, re-execs
# via Homebrew bash when available.

# macOS ships bash 3.2; re-exec under a modern bash when needed.
if [[ -z "${BASH_VERSINFO:-}" || "${BASH_VERSINFO[0]}" -lt 4 ]]; then
  for _bash in /opt/homebrew/bin/bash /usr/local/bin/bash; do
    if [[ -x "$_bash" ]]; then
      exec "$_bash" "$0" "$@"
    fi
  done
  echo "error: need bash >= 4 (install with: brew install bash)" >&2
  exit 1
fi

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SKILL_NAME="remote-memory"
BASE="${MEMORY_API_BASE:-https://llmcontext.duckdns.org}"
BASE="${BASE%/}"

c_green=$'\033[32m'; c_yellow=$'\033[33m'; c_cyan=$'\033[36m'; c_red=$'\033[31m'
c_bold=$'\033[1m'; c_dim=$'\033[2m'; c_reset=$'\033[0m'
# Progress goes to stderr so command substitutions only capture skill body.
info() { printf "%sℹ%s %s\n" "$c_cyan" "$c_reset" "$1" >&2; }
ok()   { printf "%s✓%s %s\n" "$c_green" "$c_reset" "$1" >&2; }
warn() { printf "%s!%s %s\n" "$c_yellow" "$c_reset" "$1" >&2; }
err()  { printf "%s✗%s %s\n" "$c_red" "$c_reset" "$1" >&2; }

DO_LIST=0; DO_DRY=0; FROM_REMOTE=0; ALSO_MEMORY=0
ONLY=()

usage() {
  sed -n '2,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list) DO_LIST=1; shift ;;
    --dry-run) DO_DRY=1; shift ;;
    --from-remote) FROM_REMOTE=1; shift ;;
    --also-memory) ALSO_MEMORY=1; shift ;;
    --only) ONLY+=("${2:-}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) err "Unknown arg: $1"; usage >&2; exit 2 ;;
  esac
done

# tool -> destination directory (skill file always SKILL.md inside)
declare -A DEST_DIR DETECT_PATH

DEST_DIR[claude]="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/$SKILL_NAME"
DETECT_PATH[claude]="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"

DEST_DIR[grok]="$HOME/.grok/skills/$SKILL_NAME"
DETECT_PATH[grok]="$HOME/.grok"

DEST_DIR[codex]="$HOME/.codex/skills/$SKILL_NAME"
DETECT_PATH[codex]="$HOME/.codex"

DEST_DIR[cursor]="$HOME/.cursor/skills/$SKILL_NAME"
DETECT_PATH[cursor]="$HOME/.cursor"

DEST_DIR[agents]="$HOME/.agents/skills/$SKILL_NAME"
DETECT_PATH[agents]="$HOME/.agents"

DEST_DIR[antigravity]="$HOME/.antigravity/skills/$SKILL_NAME"
DETECT_PATH[antigravity]="$HOME/.antigravity"

DEST_DIR[kilocode]="$HOME/.kilo/skills/$SKILL_NAME"
DETECT_PATH[kilocode]="$HOME/.kilo"

DEST_DIR[opencode]="$HOME/.config/opencode/skills/$SKILL_NAME"
DETECT_PATH[opencode]="$HOME/.config/opencode"

# Always install into the repo pack so installers / zip packs stay current.
DEST_DIR[repo]="$REPO_ROOT/remote-memory"
DETECT_PATH[repo]="$REPO_ROOT"

TOOLS=(claude grok codex cursor agents antigravity kilocode opencode repo)

detected() {
  local name="$1"
  [[ -d "${DETECT_PATH[$name]:-}" ]]
}

build_skill_md() {
  local prompt="" tmp
  tmp="$(mktemp)"

  if [[ "$FROM_REMOTE" -eq 0 ]]; then
    if (
      cd "$REPO_ROOT/server" &&
      python3 - <<'PY' >"$tmp" 2>/dev/null
import os, sys
sys.path.insert(0, os.getcwd())
try:
    from memory_mcp.web.api_guide import build_skill_prompt
except Exception as exc:
    sys.stderr.write(f"local build failed: {exc}\n")
    sys.exit(1)
base = os.environ.get("MEMORY_API_BASE", "https://llmcontext.duckdns.org").rstrip("/")
print(build_skill_prompt(base), end="")
PY
    ); then
      prompt="$(cat "$tmp")"
      info "built skill prompt from local api_guide.py (base=$BASE)"
    else
      warn "local Python build failed; falling back to remote host"
      FROM_REMOTE=1
    fi
  fi

  if [[ -z "$prompt" || "$FROM_REMOTE" -eq 1 ]]; then
    if ! curl -fsS "${BASE}/api/skill-prompt?format=text" >"$tmp"; then
      err "could not fetch ${BASE}/api/skill-prompt"
      rm -f "$tmp"
      exit 1
    fi
    prompt="$(cat "$tmp")"
    info "fetched skill prompt from ${BASE}/api/skill-prompt"
  fi
  rm -f "$tmp"

  # Ensure YAML frontmatter (builder usually emits it; fallback stays always-on).
  if [[ "$prompt" == ---$'\n'* ]] || [[ "$prompt" == $'---\n'* ]]; then
    printf '%s\n' "$prompt"
  else
    cat <<EOF
---
name: remote-memory
description: >-
  ALWAYS-ON global remote memory at ${BASE}. Use at session start, during work,
  and at end of every substantial task. Recall preferences + relevant memory;
  store/update durable knowledge; sync this skill to local tools; run skills-sync
  when available. Triggers: any task, remember, recall, save, decision,
  preference, review, setup, end of task, skills sync.
---

${prompt}
EOF
  fi
}

write_skill() {
  local dest_dir="$1"
  local content="$2"
  local dest="$dest_dir/SKILL.md"
  if [[ "$DO_DRY" -eq 1 ]]; then
    info "would write: $dest"
    return
  fi
  mkdir -p "$dest_dir"
  printf '%s\n' "$content" >"$dest"
  ok "synced: $dest"
}

# Also drop a short .env.example next to the skill (never overwrites tokens).
write_env_example() {
  local dest_dir="$1"
  local f="$dest_dir/.env.example"
  if [[ "$DO_DRY" -eq 1 ]]; then
    info "would write: $f"
    return
  fi
  cat >"$f" <<EOF
# Remote memory HTTP API
MEMORY_API_BASE=${BASE}
MEMORY_API_TOKEN=mem_tok_REPLACE_ME
EOF
}

if [[ "$DO_LIST" -eq 1 ]]; then
  printf "\n%s[ remote-memory skill — destinations ]%s\n" "$c_bold" "$c_reset"
  printf "%-14s %-10s %s\n" "TOOL" "PRESENT" "DESTINATION"
  for name in "${TOOLS[@]}"; do
    local_state="no"
    detected "$name" && local_state="yes"
    printf "%-14s %-10s %s%s%s\n" \
      "$name" "$local_state" "$c_dim" "${DEST_DIR[$name]}/SKILL.md" "$c_reset"
  done
  exit 0
fi

printf "\n%s[ sync remote-memory skill → global LLM dirs ]%s\n" "$c_bold" "$c_reset"
export MEMORY_API_BASE="$BASE"
SKILL_MD="$(build_skill_md)"

# Sanity: must document PATCH + always-on end-of-task loop.
if ! grep -q "PATCH" <<<"$SKILL_MD"; then
  warn "skill body has no PATCH section (remote host may be stale — redeploy or use local build)"
fi
if ! grep -qE "ALWAYS-ON|End-of-task" <<<"$SKILL_MD"; then
  warn "skill body missing ALWAYS-ON / End-of-task checklist (remote host may be stale — redeploy or use local build)"
fi
if ! grep -qE "sync-remote-skill|skills-sync" <<<"$SKILL_MD"; then
  warn "skill body missing sync-remote-skill / skills-sync guidance (remote host may be stale)"
fi

install_one() {
  local name="$1"
  if [[ "$name" != "repo" ]] && ! detected "$name"; then
    info "$name not detected (skip)"
    return
  fi
  write_skill "${DEST_DIR[$name]}" "$SKILL_MD"
  write_env_example "${DEST_DIR[$name]}"

  if [[ "$ALSO_MEMORY" -eq 1 && "$name" != "repo" ]]; then
    # Mirror into legacy "memory" skill name so older skill lookups still work.
    local legacy
    legacy="$(dirname "${DEST_DIR[$name]}")/memory"
    write_skill "$legacy" "$SKILL_MD"
  fi
}

if [[ ${#ONLY[@]} -gt 0 ]]; then
  for name in "${ONLY[@]}"; do
    [[ -n "${DEST_DIR[$name]:-}" ]] || { err "unknown tool: $name (known: ${TOOLS[*]})"; exit 2; }
    install_one "$name"
  done
else
  for name in "${TOOLS[@]}"; do
    install_one "$name"
  done
fi

printf "\n%sDone.%s\n" "$c_bold" "$c_reset"
info "Set token:  ${c_bold}export MEMORY_API_TOKEN=mem_tok_…${c_reset}  (admin UI → API Tokens)"
info "Base URL:   ${c_bold}${BASE}${c_reset}"
info "Redeploy host after server changes so /api/skill-prompt stays current."
