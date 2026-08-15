#!/usr/bin/env bash
# memctl.sh — manage the memory skill: set/test credentials, start/stop the
# MCP server, view status/logs.
#
# Usage:
#   memctl.sh set-creds                 # interactive: prompt for Mongo + R2
#   memctl.sh set-creds --mongodb-uri X --r2-account-id A ...   # non-interactive
#   memctl.sh test-creds                # verify both connections
#   memctl.sh start                     # run the MCP server (background, PID file)
#   memctl.sh stop                      # stop the backgrounded server
#   memctl.sh restart
#   memctl.sh status
#   memctl.sh logs
#   memctl.sh env                       # print the env-file path + masked values
#   memctl.sh gui                       # open the desktop GUI for creds + test
#   memctl.sh web                       # open the modern web UI in your browser
#
# Credentials are stored in an env file (default ~/.config/memory/memory.env,
# mode 0600). `start` and `test-creds` export these before invoking the Python
# entry points, so env vars take precedence over config.toml. If you prefer the
# TOML file instead, run `memory setup` (writes ~/.config/memory/config.toml).
#
# NOTE on start/stop: the MCP server speaks stdio and is normally spawned by
# your LLM client (Claude/Codex/Continue/...). This script's `start` keeps it
# running standalone (stdin held open so it doesn't exit) for manual/inspection
# use. For real agent use, register it in the client instead — see
# references/mcp-registration.md.

set -euo pipefail

# ── Paths ───────────────────────────────────────────────────────────────
CONFIG_DIR="${MEMORY_CONFIG_DIR:-$HOME/.config/memory}"
ENV_FILE="$CONFIG_DIR/memory.env"
STATE_DIR="${MEMORY_STATE_DIR:-$HOME/.local/state/memory}"
PID_FILE="$STATE_DIR/memory-mcp.pid"
LOG_FILE="$STATE_DIR/memory-mcp.log"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SERVER_DIR="$SKILL_DIR/server"

# ── Colors / output ─────────────────────────────────────────────────────
if [[ -t 1 ]]; then
  C_GREEN=$'\033[32m'; C_YELLOW=$'\033[33m'; C_CYAN=$'\033[36m'
  C_RED=$'\033[31m'; C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'; C_RESET=$'\033[0m'
else
  C_GREEN=""; C_YELLOW=""; C_CYAN=""; C_RED=""; C_BOLD=""; C_DIM=""; C_RESET=""
fi
info() { printf "%sℹ%s %s\n" "$C_CYAN" "$C_RESET" "$1"; }
ok()   { printf "%s✓%s %s\n" "$C_GREEN" "$C_RESET" "$1"; }
warn() { printf "%s!%s %s\n" "$C_YELLOW" "$C_RESET" "$1"; }
err()  { printf "%s✗%s %s\n" "$C_RED" "$C_RESET" "$1" >&2; }
die()  { err "$1"; exit "${2:-1}"; }

# ── Resolve the command to run the server / cli ─────────────────────────
# Prints a single string suitable for `eval`/backgrounding. Order:
#   1. installed console scripts (memory-mcp / memory)
#   2. python -m memory_mcp.server  (package importable)
#   3. python scripts/memory.py      (run from source, no install)
resolve_server_cmd() {
  if command -v memory-mcp >/dev/null 2>&1; then
    echo "memory-mcp"
  elif _python -c "import memory_mcp.server" >/dev/null 2>&1; then
    echo "$(_python) -m memory_mcp.server"
  elif [[ -f "$SCRIPT_DIR/memory.py" ]]; then
    echo "$(_python) $SCRIPT_DIR/memory.py __mcp_server__"
  else
    return 1
  fi
}

resolve_cli_cmd() {
  if command -v memory >/dev/null 2>&1; then
    echo "memory"
  elif _python -c "import memory_mcp.cli" >/dev/null 2>&1; then
    echo "$(_python) -m memory_mcp"
  elif [[ -f "$SCRIPT_DIR/memory.py" ]]; then
    echo "$(_python) $SCRIPT_DIR/memory.py"
  else
    return 1
  fi
}

_python() {
  command -v python3 >/dev/null 2>&1 && echo python3 || echo python
}

# ── Env file helpers ────────────────────────────────────────────────────
ensure_dirs() {
  mkdir -p "$CONFIG_DIR" "$STATE_DIR"
  chmod 700 "$CONFIG_DIR" 2>/dev/null || true
}

load_env() {
  if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
  fi
}

# Read a value from the current env file (for showing defaults). $1 = var name.
envval() { (load_env; printf '%s' "${!1:-}"); }

mask() {
  local v="$1"
  if [[ -z "$v" ]]; then printf ''; return; fi
  if ((${#v} <= 8)); then printf '%s' "${v//?/*}"; else
    printf '%s…%s (%d chars)' "${v:0:3}" "${v: -3}" "${#v}"
  fi
}

require_creds() {
  load_env
  local missing=()
  [[ -n "${MONGODB_URI:-}" ]]      || missing+=(MONGODB_URI)
  [[ -n "${R2_ACCOUNT_ID:-}" ]]    || missing+=(R2_ACCOUNT_ID)
  [[ -n "${R2_ACCESS_KEY_ID:-}" ]] || missing+=(R2_ACCESS_KEY_ID)
  [[ -n "${R2_SECRET_ACCESS_KEY:-}" ]] || missing+=(R2_SECRET_ACCESS_KEY)
  if ((${#missing[@]})); then
    die "Missing credentials: ${missing[*]}. Run '$(basename "$0") set-creds'."
  fi
}

# ── set-creds ───────────────────────────────────────────────────────────
cmd_set_creds() {
  ensure_dirs

  # Defaults from existing env file (so re-running preserves values).
  local d_mongo d_db d_coll d_acct d_ak d_sk d_bucket d_endpoint d_public d_ttl
  d_mongo="$(envval MONGODB_URI)"
  d_db="$(envval MONGODB_DB)"; d_db="${d_db:-llm_memory}"
  d_coll="$(envval MEMORY_COLLECTION)"; d_coll="${d_coll:-memories}"
  d_acct="$(envval R2_ACCOUNT_ID)"
  d_ak="$(envval R2_ACCESS_KEY_ID)"
  d_sk="$(envval R2_SECRET_ACCESS_KEY)"
  d_bucket="$(envval R2_BUCKET)"; d_bucket="${d_bucket:-llm-memory}"
  d_endpoint="$(envval R2_ENDPOINT)"
  d_public="$(envval R2_PUBLIC_BASE)"
  d_ttl="$(envval R2_PRESIGN_TTL)"; d_ttl="${d_ttl:-3600}"

  # Non-interactive flag overrides.
  local interactive=1
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --mongodb-uri)         MONGODB_URI="$2"; d_mongo="$2"; shift 2 ;;
      --mongodb-db)          d_db="$2"; shift 2 ;;
      --memory-collection)   d_coll="$2"; shift 2 ;;
      --r2-account-id)       R2_ACCOUNT_ID="$2"; d_acct="$2"; shift 2 ;;
      --r2-access-key-id)    R2_ACCESS_KEY_ID="$2"; d_ak="$2"; shift 2 ;;
      --r2-secret-access-key) R2_SECRET_ACCESS_KEY="$2"; d_sk="$2"; shift 2 ;;
      --r2-bucket)           d_bucket="$2"; shift 2 ;;
      --r2-endpoint)         d_endpoint="$2"; shift 2 ;;
      --r2-public-base)      d_public="$2"; shift 2 ;;
      --r2-presign-ttl)      d_ttl="$2"; shift 2 ;;
      --non-interactive|-n)  interactive=0; shift ;;
      *) die "set-creds: unknown option '$1'" 2 ;;
    esac
  done

  if [[ $interactive -eq 1 ]]; then
    printf "%s[memory] set credentials%s (Enter = keep current; secrets hidden)\n" "$C_BOLD" "$C_RESET"

    MONGODB_URI="$(prompt "MONGODB_URI (Atlas connection string)" "$d_mongo" 1)"
    d_db="$(prompt "MONGODB_DB" "$d_db" 0)"
    d_coll="$(prompt "MEMORY_COLLECTION" "$d_coll" 0)"
    R2_ACCOUNT_ID="$(prompt "R2_ACCOUNT_ID" "$d_acct" 0)"
    R2_ACCESS_KEY_ID="$(prompt "R2_ACCESS_KEY_ID" "$d_ak" 1)"
    R2_SECRET_ACCESS_KEY="$(prompt "R2_SECRET_ACCESS_KEY" "$d_sk" 1)"
    d_bucket="$(prompt "R2_BUCKET" "$d_bucket" 0)"
    # Derive endpoint from account id if blank.
    local ep_default="$d_endpoint"
    [[ -z "$ep_default" && -n "$R2_ACCOUNT_ID" ]] && ep_default="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    d_endpoint="$(prompt "R2_ENDPOINT (blank = auto)" "$ep_default" 0)"
    d_public="$(prompt "R2_PUBLIC_BASE (blank = private bucket)" "$d_public" 0)"
    d_ttl="$(prompt "R2_PRESIGN_TTL (seconds)" "$d_ttl" 0)"
  fi

  # Validate required.
  local miss=()
  [[ -n "${MONGODB_URI:-}" ]] || miss+=MONGODB_URI
  [[ -n "${R2_ACCOUNT_ID:-}" ]] || miss+=R2_ACCOUNT_ID
  [[ -n "${R2_ACCESS_KEY_ID:-}" ]] || miss+=R2_ACCESS_KEY_ID
  [[ -n "${R2_SECRET_ACCESS_KEY:-}" ]] || miss+=R2_SECRET_ACCESS_KEY
  ((${#miss[@]})) && die "Missing required: ${miss[*]}"

  # Derive endpoint if still blank.
  [[ -z "${d_endpoint:-}" && -n "${R2_ACCOUNT_ID}" ]] && d_endpoint="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"

  # Write env file (0600).
  {
    cat <<EOF
# memory skill credentials — generated by memctl.sh
# $(date -u +"%Y-%m-%dT%H:%M:%SZ")
MONGODB_URI=$(qsh "$MONGODB_URI")
MONGODB_DB=$(qsh "$d_db")
MEMORY_COLLECTION=$(qsh "$d_coll")
R2_ACCOUNT_ID=$(qsh "$R2_ACCOUNT_ID")
R2_ACCESS_KEY_ID=$(qsh "$R2_ACCESS_KEY_ID")
R2_SECRET_ACCESS_KEY=$(qsh "$R2_SECRET_ACCESS_KEY")
R2_BUCKET=$(qsh "$d_bucket")
R2_ENDPOINT=$(qsh "$d_endpoint")
R2_PUBLIC_BASE=$(qsh "$d_public")
R2_PRESIGN_TTL=$(qsh "$d_ttl")
EOF
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  ok "Saved credentials to $ENV_FILE (chmod 600)"
  info "Test them with:  $(basename "$0") test-creds"
}

# Prompt with default; $1=label, $2=default, $3=secret(0/1). Returns value on
# stdout ONLY (prompt text + newline go to stderr, so command substitution
# captures just the value).
prompt() {
  local label="$1" default="$2" secret="${3:-0}" input
  local hint=""
  if [[ -n "$default" ]]; then
    if [[ "$secret" == "1" ]]; then hint=" [$(mask "$default")]"; else hint=" [$default]"; fi
  fi
  if [[ "$secret" == "1" ]]; then
    # -s hides input; send prompt + post-newline to stderr.
    read -r -s -p "$label$hint: " input || true
    printf '\n' >&2
  else
    read -r -p "$label$hint: " input || true
  fi
  printf '%s' "${input:-$default}"
}

# Shell-quote a value for safe sourcing.
qsh() { printf "'%s'" "${1//\'/\'\\\'\'}"; }

# ── test-creds ──────────────────────────────────────────────────────────
cmd_test_creds() {
  load_env
  require_creds
  local rc=0

  printf "%s[ testing connections ]%s\n" "$C_BOLD" "$C_RESET"

  # Prefer the Python CLI's own check (uses pymongo + boto3 — most accurate).
  local cli
  if cli="$(resolve_cli_cmd)"; then
    info "Using: $cli setup --check"
    if $cli setup --check; then
      ok "memory setup --check passed"
    else
      rc=$?
      err "memory setup --check failed (exit $rc)"
    fi
    return $rc
  fi

  warn "memory CLI not installed — falling back to lightweight checks."
  warn "Install for accurate tests:  pip install -e \"$SERVER_DIR\""

  # Fallback 1: MongoDB reachability (socket connect to host:27017).
  if test_mongo_socket; then ok "MongoDB host reachable"; else rc=1; fi
  # Fallback 2: R2 endpoint reachability (unauth HEAD → any HTTP response).
  if test_r2_reachable; then ok "R2 endpoint reachable"; else rc=1; fi

  if [[ $rc -eq 0 ]]; then ok "Reachability checks passed (auth not verified)."
  else err "One or more checks failed."; fi
  return $rc
}

test_mongo_socket() {
  # Best-effort: parse host (+srv → hostname on :27017). Weak but dep-free.
  local uri="${MONGODB_URI:?}" host port
  host="$(printf '%s' "$uri" | sed -E 's#^[^/]*://##; s#/.*##; s#.*@##; s#,.*##; s#^\[##; s#\].*##')"
  port="$(printf '%s' "$host" | sed -E 's#.*:##')"
  host="$(printf '%s' "$host" | sed -E 's#:.*##')"
  [[ -n "$port" ]] || port=27017
  [[ -n "$host" ]] || { err "Could not parse host from MONGODB_URI"; return 1; }
  info "Mongo: connecting to $host:$port …"
  if command -v nc >/dev/null 2>&1; then
    nc -z -w 5 "$host" "$port" 2>/dev/null && return 0
  elif command -v timeout >/dev/null 2>&1; then
    # bash /dev/tcp fallback
    timeout 5 bash -c "exec 3<>/dev/tcp/$host/$port" 2>/dev/null && return 0
  fi
  err "Mongo host unreachable (or no netcat/timeout tooling)"
  return 1
}

test_r2_reachable() {
  local endpoint="${R2_ENDPOINT:-}"
  [[ -n "$endpoint" ]] && endpoint="${endpoint%/}" || \
    endpoint="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
  local url="$endpoint/${R2_BUCKET:-llm-memory}"
  info "R2: HEAD $url"
  if command -v curl >/dev/null 2>&1; then
    local code
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 "$url" 2>/dev/null || true)"
    if [[ "$code" =~ ^[2-5]..$ ]]; then
      # Any HTTP response (incl. 403/404) means the endpoint is reachable.
      info "R2 responded (HTTP $code; auth verified separately by the CLI)"
      return 0
    fi
  fi
  err "R2 endpoint unreachable"
  return 1
}

# ── start / stop / restart / status / logs ──────────────────────────────
is_running() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid; pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  [[ -n "$pid" ]] || return 1
  kill -0 "$pid" 2>/dev/null
}

cmd_start() {
  ensure_dirs
  load_env
  require_creds

  if is_running; then die "Already running (PID $(cat "$PID_FILE")). Use 'restart' to reload."; fi

  local server_cmd
  server_cmd="$(resolve_server_cmd)" || die "memory MCP server not found.
Install it first:  pip install -e \"$SERVER_DIR\"
or run from source: python \"$SCRIPT_DIR/memory.py\""

  info "Starting memory MCP server: $server_cmd"
  # stdio server: hold stdin open with `tail -f /dev/null` so it doesn't EOF-exit.
  # stdout/stderr → log file. Disown so it survives this shell.
  mkdir -p "$STATE_DIR"
  : > "$LOG_FILE"
  nohup bash -c "exec $server_cmd" < <(tail -f /dev/null 2>/dev/null) >> "$LOG_FILE" 2>&1 &
  local pid=$!
  echo "$pid" > "$PID_FILE"
  disown "$pid" 2>/dev/null || true
  sleep 0.5
  if kill -0 "$pid" 2>/dev/null; then
    ok "Started (PID $pid). Logs: $LOG_FILE"
    info "Stop with:  $(basename "$0") stop"
    warn "For agent use, register the server in your client (references/mcp-registration.md)."
  else
    err "Server exited immediately. Check $LOG_FILE."
    rm -f "$PID_FILE"
    return 1
  fi
}

cmd_stop() {
  if ! is_running; then
    warn "Not running."
    rm -f "$PID_FILE" 2>/dev/null || true
    return 0
  fi
  local pid; pid="$(cat "$PID_FILE")"
  info "Stopping PID $pid …"
  kill "$pid" 2>/dev/null || true
  # Wait briefly, then force.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.3
  done
  if kill -0 "$pid" 2>/dev/null; then
    warn "Did not exit; sending SIGKILL"
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  ok "Stopped."
}

cmd_restart() { cmd_stop; cmd_start; }

cmd_status() {
  if is_running; then
    local pid; pid="$(cat "$PID_FILE")"
    ok "Running (PID $pid)"
    info "Log: $LOG_FILE"
  else
    warn "Not running."
  fi
  load_env
  if [[ -n "${MONGODB_URI:-}" ]]; then info "MongoDB: configured (db=${MONGODB_DB:-llm_memory})";
  else warn "MongoDB: not set"; fi
  if [[ -n "${R2_ACCOUNT_ID:-}" ]]; then info "R2: configured (bucket=${R2_BUCKET:-llm-memory})";
  else warn "R2: not set"; fi
}

cmd_logs() {
  [[ -f "$LOG_FILE" ]] || die "No log file yet ($LOG_FILE)."
  local n="${1:-50}"
  if [[ "${1:-}" == "-f" ]]; then tail -f "$LOG_FILE"; else tail -n "$n" "$LOG_FILE"; fi
}

cmd_env() {
  info "Env file: $ENV_FILE"
  if [[ ! -f "$ENV_FILE" ]]; then warn "(not created yet)"; return; fi
  load_env
  printf "  MONGODB_URI=%s\n" "$(mask "${MONGODB_URI:-}")"
  printf "  MONGODB_DB=%s\n" "${MONGODB_DB:-}"
  printf "  MEMORY_COLLECTION=%s\n" "${MEMORY_COLLECTION:-}"
  printf "  R2_ACCOUNT_ID=%s\n" "${R2_ACCOUNT_ID:-}"
  printf "  R2_ACCESS_KEY_ID=%s\n" "$(mask "${R2_ACCESS_KEY_ID:-}")"
  printf "  R2_SECRET_ACCESS_KEY=%s\n" "$(mask "${R2_SECRET_ACCESS_KEY:-}")"
  printf "  R2_BUCKET=%s\n" "${R2_BUCKET:-}"
  printf "  R2_ENDPOINT=%s\n" "${R2_ENDPOINT:-}"
  printf "  R2_PUBLIC_BASE=%s\n" "${R2_PUBLIC_BASE:-}"
  printf "  R2_PRESIGN_TTL=%s\n" "${R2_PRESIGN_TTL:-}"
}

cmd_gui() {
  local cli
  cli="$(resolve_cli_cmd)" || die "memory CLI not installed.
Install it first:  pip install -e \"$SERVER_DIR\""
  info "Opening setup GUI ($cli setup --gui)…"
  exec $cli setup --gui
}

cmd_web() {
  local cli
  cli="$(resolve_cli_cmd)" || die "memory CLI not installed.
Install it first:  pip install -e \"$SERVER_DIR\""
  info "Opening web UI ($cli ui)…"
  exec $cli ui "$@"
}

usage() {
  sed -n '2,28p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit 0
}

# ── Dispatch ────────────────────────────────────────────────────────────
cmd="${1:-help}"
[[ $# -gt 0 ]] && shift
case "$cmd" in
  set-creds)   cmd_set_creds "$@" ;;
  test-creds)  cmd_test_creds "$@" ;;
  start)       cmd_start "$@" ;;
  stop)        cmd_stop "$@" ;;
  restart)     cmd_restart "$@" ;;
  status)      cmd_status "$@" ;;
  logs)        cmd_logs "$@" ;;
  env)         cmd_env "$@" ;;
  gui)         cmd_gui "$@" ;;
  web)         cmd_web "$@" ;;
  help|-h|--help) usage ;;
  *) die "Unknown command '$cmd'. Try 'help'." 2 ;;
esac
