#!/usr/bin/env bash
# restore.sh — install the `memory` skill globally and/or inject it into a project.
#
# Mirrors the obsidian-setup installer convention:
#   - copies the right instruction file into each detected tool's global skills dir
#   - registers the memory MCP server (stdio) in each tool that supports it
#   - idempotent: skips if already present; never overwrites existing config
#   - sentinel-guarded project injection
#
# Usage:
#   ./restore.sh                          # global + current project
#   ./restore.sh --global-only            # global skills + MCP registration
#   ./restore.sh --project-only           # only inject into current project
#   ./restore.sh --project /path/to/repo  # inject into a specific project
#
# Requires: bash, cp/mkdir. MCP registration is best-effort (skips tools not
# installed). Run `memory setup` separately to configure Mongo + R2.

set -euo pipefail

# ── Helpers ────────────────────────────────────────────────────────────
c_green=$'\033[32m'; c_yellow=$'\033[33m'; c_cyan=$'\033[36m'; c_red=$'\033[31m'
c_bold=$'\033[1m'; c_reset=$'\033[0m'

info() { printf "%sℹ%s %s\n" "$c_cyan" "$c_reset" "$1"; }
ok()   { printf "%s✓%s %s\n" "$c_green" "$c_reset" "$1"; }
warn() { printf "%s!%s %s\n" "$c_yellow" "$c_reset" "$1"; }
err()  { printf "%s✗%s %s\n" "$c_red" "$c_reset" "$1" >&2; }

SKILL_NAME="memory"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SENTINEL_START="## memory skill (global memory)"
SENTINEL_END="## end memory skill"

DO_GLOBAL=1
DO_PROJECT=1
PROJECT_PATH="$(pwd)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --global-only)  DO_PROJECT=0; shift ;;
    --project-only) DO_GLOBAL=0; shift ;;
    --project)      DO_PROJECT=1; PROJECT_PATH="${2:-.}"; shift 2 ;;
    -h|--help)
      sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) err "Unknown arg: $1"; exit 2 ;;
  esac
done

# ── Global install ─────────────────────────────────────────────────────
install_file() {
  local src="$1" dest_dir="$2" dest_file="$3"
  mkdir -p "$dest_dir"
  if [[ -f "$dest_dir/$dest_file" ]]; then
    warn "exists: $dest_dir/$dest_file (skipped)"
  else
    cp "$src" "$dest_dir/$dest_file"
    ok "installed: $dest_dir/$dest_file"
  fi
}

register_mcp_cli() {
  # $1 = cli name (claude|codex), $2.. = args
  local cli="$1"; shift
  if command -v "$cli" >/dev/null 2>&1; then
    if "$cli" mcp list 2>/dev/null | grep -qi "^$SKILL_NAME\b\|memory_store"; then
      warn "$cli: memory MCP already registered"
    else
      if "$cli" mcp add "$@" >/dev/null 2>&1; then
        ok "$cli: registered memory MCP"
      else
        warn "$cli: mcp add failed (register manually — see references/mcp-registration.md)"
      fi
    fi
  fi
}

if [[ "$DO_GLOBAL" -eq 1 ]]; then
  printf "\n%s[ global install ]%s\n" "$c_bold" "$c_reset"

  # Claude Code — SKILL.md
  if [[ -d "$HOME/.claude" || -n "${CLAUDE_CONFIG_DIR:-}" ]]; then
    install_file "$SCRIPT_DIR/claude/SKILL.md" \
      "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/$SKILL_NAME" "SKILL.md"
    register_mcp_cli claude claude mcp add "$SKILL_NAME" -- python -m memory_mcp.server
  else
    info "Claude Code not detected (skipped)"
  fi

  # Codex / Copilot CLI — AGENTS.md in ~/.codex/skills/
  if [[ -d "$HOME/.codex" ]]; then
    install_file "$SCRIPT_DIR/codex/AGENTS.md" "$HOME/.codex/skills/$SKILL_NAME" "AGENTS.md"
    if command -v codex >/dev/null 2>&1; then
      register_mcp_cli codex codex mcp add "$SKILL_NAME" -- python -m memory_mcp.server
    fi
  else
    info "Codex not detected (skipped)"
  fi

  # Antigravity
  if [[ -d "$HOME/.antigravity" ]]; then
    install_file "$SCRIPT_DIR/antigravity/SKILL.md" \
      "$HOME/.antigravity/skills/$SKILL_NAME" "SKILL.md"
  else
    info "Antigravity not detected (skipped)"
  fi

  # ZCode (user scope skills live under ~/.agents/skills by convention)
  if [[ -d "$HOME/.agents" ]]; then
    install_file "$SCRIPT_DIR/SKILL.md" "$HOME/.agents/skills/$SKILL_NAME" "SKILL.md"
  else
    info "~/.agents not detected (skipped)"
  fi

  info "Continue / Cline / Roo / Kilocode / Opencode: see references/mcp-registration.md"
fi

# ── Project injection ──────────────────────────────────────────────────
inject_block() {
  # $1 = target file, $2 = block content
  local target="$1" block="$2"
  mkdir -p "$(dirname "$target")"
  if [[ -f "$target" ]] && grep -q "$SENTINEL_START" "$target"; then
    warn "already injected: $target"
    return
  fi
  printf "\n%s\n%s\n%s\n" "$SENTINEL_START" "$block" "$SENTINEL_END" >> "$target"
  ok "injected: $target"
}

PROJECT_BLOCK="Uses the \`memory\` skill for global, cross-LLM memory (MongoDB Atlas
index + Cloudflare R2 content). Run \`memory setup\` once to configure, then:
- store decisions/facts/preferences with \`memory store\` (or the memory_store MCP tool)
- recall with \`memory search\` / \`memory_get\`
- scope: global | project | agent | user (default global)
See references/setup.md, references/tools.md, references/mcp-registration.md."

if [[ "$DO_PROJECT" -eq 1 ]]; then
  printf "\n%s[ project injection → %s ]%s\n" "$c_bold" "$PROJECT_PATH" "$c_reset"
  if [[ ! -d "$PROJECT_PATH" ]]; then
    err "project path does not exist: $PROJECT_PATH"
    exit 1
  fi

  inject_block "$PROJECT_PATH/AGENTS.md" "$PROJECT_BLOCK"
  inject_block "$PROJECT_PATH/CLAUDE.md" "$PROJECT_BLOCK"
  inject_block "$PROJECT_PATH/.github/copilot-instructions.md" "$PROJECT_BLOCK"
  inject_block "$PROJECT_PATH/.clinerules" "$PROJECT_BLOCK"
  inject_block "$PROJECT_PATH/.roorules" "$PROJECT_BLOCK"
  mkdir -p "$PROJECT_PATH/.kilocode/rules"
  inject_block "$PROJECT_PATH/.kilocode/rules/memory.md" "$PROJECT_BLOCK"
  inject_block "$PROJECT_PATH/.opencode/instructions.md" "$PROJECT_BLOCK"
fi

# ── Wrap up ────────────────────────────────────────────────────────────
printf "\n%sDone.%s\n" "$c_bold" "$c_reset"
info "Next: configure credentials with  ${c_bold}memory setup${c_reset}"
info "Then: ${c_bold}memory store --content ...${c_reset}  /  ${c_bold}memory search \"query\"${c_reset}"
info "Verify the MCP server: ${c_bold}memory setup --check${c_reset}"
