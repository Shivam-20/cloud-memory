#!/usr/bin/env bash
# install.sh — install the `memory` skill into every detected LLM tool's
# global skills / rules directory, so each tool's agent can use it.
#
# Usage:
#   ./install.sh                          # install into all detected tools
#   ./install.sh --list                   # show detection table only
#   ./install.sh --dry-run                # show what would happen, write nothing
#   ./install.sh --force                  # overwrite already-installed files
#   ./install.sh --only claude --only codex   # install specific tools
#   ./install.sh --all                    # install everywhere, even if not detected
#   ./install.sh --remove                 # remove the installed skill files
#
# This only installs the *skill instructions*. Registering the MCP server
# (so agents can actually call the memory_* tools) is a separate step:
#   ./restore.sh --global-only
#
# Requires: bash >= 4, cp/mkdir/rm. Idempotent — never overwrites unless --force.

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

SKILL_NAME="memory"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Output helpers ──────────────────────────────────────────────────────
c_green=$'\033[32m'; c_yellow=$'\033[33m'; c_cyan=$'\033[36m'; c_red=$'\033[31m'
c_bold=$'\033[1m'; c_dim=$'\033[2m'; c_reset=$'\033[0m'

info() { printf "%sℹ%s %s\n" "$c_cyan" "$c_reset" "$1"; }
ok()   { printf "%s✓%s %s\n" "$c_green" "$c_reset" "$1"; }
warn() { printf "%s!%s %s\n" "$c_yellow" "$c_reset" "$1"; }
err()  { printf "%s✗%s %s\n" "$c_red" "$c_reset" "$1" >&2; }

# ── Tool registry ───────────────────────────────────────────────────────
# One entry per LLM tool: source file(s) inside this repo + target path in
# the tool's global config. Detection decides whether the tool is present.

declare -A SRC DEST EXTRA

SRC[claude]="claude/SKILL.md"
DEST[claude]="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/$SKILL_NAME/SKILL.md"

SRC[codex]="codex/AGENTS.md"
DEST[codex]="$HOME/.codex/skills/$SKILL_NAME/AGENTS.md"

SRC[copilot]="copilot/SKILL.md"
DEST[copilot]="$HOME/.codex/skills/$SKILL_NAME/SKILL.md"

SRC[opencode]="opencode/instructions.md"
DEST[opencode]="$HOME/.config/opencode/skills/$SKILL_NAME/SKILL.md"

SRC[antigravity]="antigravity/SKILL.md"
DEST[antigravity]="$HOME/.antigravity/skills/$SKILL_NAME/SKILL.md"

SRC[agents]="SKILL.md"
EXTRA[agents]="agents/openai.yaml"
DEST[agents]="$HOME/.agents/skills/$SKILL_NAME/SKILL.md"

SRC[cline]="cline/.clinerules"
DEST[cline]="$HOME/.clinerules/memory.md"

SRC[roo]="roo/.roorules"
DEST[roo]="$HOME/.roorules/memory.md"

SRC[kilocode]="SKILL.md"
DEST[kilocode]="$HOME/.kilo/skills/$SKILL_NAME/SKILL.md"

SRC[continue]="continue/config.snippet.json"
DEST[continue]="$HOME/.continue/memory-config.snippet.json"

SRC[grok]="remote-memory/SKILL.md"
DEST[grok]="$HOME/.grok/skills/remote-memory/SKILL.md"

TOOLS=(claude codex copilot opencode antigravity agents cline roo kilocode continue grok)

# MCP-only tools: no skill file to install, but the server can be registered.
# (Handled by restore.sh; listed here for --list visibility.)

# ── Detection ────────────────────────────────────────────────────────────
detected() {
  local name="$1"
  case "$name" in
    claude)      [[ -n "${CLAUDE_CONFIG_DIR:-}" || -d "$HOME/.claude" ]] ;;
    codex|copilot) [[ -d "$HOME/.codex" ]] ;;
    opencode)    [[ -d "$HOME/.config/opencode" ]] ;;
    antigravity) [[ -d "$HOME/.antigravity" ]] ;;
    agents)      [[ -d "$HOME/.agents" ]] ;;
    cline)       [[ -d "$HOME/.clinerules" ]] ;;
    roo)         [[ -d "$HOME/.roorules" ]] ;;
    kilocode)    [[ -d "$HOME/.kilo" ]] ;;
    continue)    [[ -d "$HOME/.continue" ]] ;;
    grok)        [[ -d "$HOME/.grok" ]] ;;
    *) return 1 ;;
  esac
}

tool_label() {
  case "$1" in
    claude) echo "Claude Code" ;; codex) echo "OpenAI Codex" ;;
    copilot) echo "Copilot CLI" ;; opencode) echo "Opencode" ;;
    antigravity) echo "Antigravity" ;; agents) echo "ZCode / agents" ;;
    cline) echo "Cline" ;; roo) echo "Roo Code" ;;
    kilocode) echo "Kilocode" ;; continue) echo "Continue" ;;
    grok) echo "Grok Build" ;;
  esac
}

# ── Args ────────────────────────────────────────────────────────────────
DO_LIST=0; DO_DRY=0; DO_FORCE=0; DO_ALL=0; DO_REMOVE=0
ONLY=()

usage() {
  sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list)  DO_LIST=1; shift ;;
    --dry-run) DO_DRY=1; shift ;;
    --force) DO_FORCE=1; shift ;;
    --all)   DO_ALL=1; shift ;;
    --remove) DO_REMOVE=1; shift ;;
    --only)  ONLY+=("${2:-}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) err "Unknown arg: $1"; usage >&2; exit 2 ;;
  esac
done

# ── Listing ─────────────────────────────────────────────────────────────
list_tools() {
  printf "\n%s[ skill install — detection ]%s\n" "$c_bold" "$c_reset"
  printf "%-14s %-10s %s\n" "TOOL" "PRESENT" "DESTINATION"
  for name in "${TOOLS[@]}"; do
    local state="no"
    detected "$name" && state="yes"
    printf "%-14s %-10s %s%s%s\n" \
      "$(tool_label "$name")" "$state" "$c_dim" "${DEST[$name]}" "$c_reset"
  done
}

# ── Install / remove ────────────────────────────────────────────────────
copy_one() {
  local src="$1" dest="$2"
  if [[ -f "$dest" && "$DO_FORCE" -ne 1 ]]; then
    if [[ "$DO_DRY" -eq 1 ]]; then
      warn "would skip (already installed, use --force to update): $dest"
    else
      warn "exists (use --force to update): $dest"
    fi
    return
  fi
  if [[ "$DO_DRY" -eq 1 ]]; then
    info "would install: $dest"
    return
  fi
  mkdir -p "$(dirname "$dest")"
  cp "$SCRIPT_DIR/$src" "$dest"
  ok "installed: $dest"
}

install_tool() {
  local name="$1"
  local label; label="$(tool_label "$name")"
  local dest="${DEST[$name]}"
  [[ -n "${SRC[$name]:-}" ]] || { warn "$label: no skill file defined"; return; }

  if [[ "$DO_ALL" -eq 0 ]] && ! detected "$name"; then
    info "$label not detected (skip; --all to install anyway)"
    return
  fi

  copy_one "${SRC[$name]}" "$dest"
  if [[ -n "${EXTRA[$name]:-}" ]]; then
    copy_one "${EXTRA[$name]}" "$(dirname "$dest")/$(basename "${EXTRA[$name]}")"
  fi
  if [[ "$name" == "continue" ]]; then
    warn "$label: snippet installed — merge it into ~/.continue/config.json manually"
  fi
}

remove_tool() {
  local name="$1"
  local label; label="$(tool_label "$name")"
  local dest="${DEST[$name]}"
  local dir
  [[ -n "${SRC[$name]:-}" ]] || return
  dir="$(dirname "$dest")"

  if [[ "$DO_DRY" -eq 1 ]]; then
    info "would remove: $dest"
    [[ -n "${EXTRA[$name]:-}" ]] && info "would remove: $dir/$(basename "${EXTRA[$name]}")"
    return
  fi
  if [[ -f "$dest" ]]; then
    rm -f "$dest"; ok "removed: $dest"
  else
    info "$label: nothing installed at $dest"
  fi
  [[ -n "${EXTRA[$name]:-}" ]] && rm -f "$dir/$(basename "${EXTRA[$name]}")"
  # Tidy empty skill dirs (only when the directory name is the skill name).
  if [[ "$(basename "$dir")" == "$SKILL_NAME" ]]; then
    rmdir "$dir" 2>/dev/null && ok "removed empty dir: $dir" || true
  fi
}

# ── Run ─────────────────────────────────────────────────────────────────
if [[ "$DO_LIST" -eq 1 ]]; then
  list_tools
  exit 0
fi

if [[ "$DO_REMOVE" -eq 1 ]]; then
  printf "\n%s[ uninstall memory skill ]%s\n" "$c_bold" "$c_reset"
  if [[ ${#ONLY[@]} -gt 0 ]]; then
    for name in "${ONLY[@]}"; do remove_tool "$name"; done
  else
    for name in "${TOOLS[@]}"; do remove_tool "$name"; done
  fi
  printf "\n%sDone.%s\n" "$c_bold" "$c_reset"
  exit 0
fi

printf "\n%s[ skill install → global LLM dirs ]%s\n" "$c_bold" "$c_reset"
if [[ ${#ONLY[@]} -gt 0 ]]; then
  for name in "${ONLY[@]}"; do
    [[ " ${TOOLS[*]} " == *" $name "* ]] || { err "unknown tool: $name (known: ${TOOLS[*]})"; exit 2; }
    install_tool "$name"
  done
else
  for name in "${TOOLS[@]}"; do install_tool "$name"; done
fi

# ── Wrap up ─────────────────────────────────────────────────────────────
printf "\n%sDone.%s\n" "$c_bold" "$c_reset"
info "Register the MCP server (agents then get the memory_* tools):  ${c_bold}./restore.sh --global-only${c_reset}"
info "Configure credentials once:  ${c_bold}memory setup${c_reset}"
