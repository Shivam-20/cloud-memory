#!/usr/bin/env bash
# Start the memory web UI on localhost with admin auth enabled.
#
# Credentials live outside the repo at ~/.config/memory/local-ui.env (0600).
# Override the path with MEMORY_UI_ENV_FILE if you keep them elsewhere.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${MEMORY_UI_ENV_FILE:-$HOME/.config/memory/local-ui.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE." >&2
  echo "Create it with mode 0600 and MEMORY_ADMIN_PASSWORD set." >&2
  exit 1
fi

perms="$(stat -f '%Lp' "$ENV_FILE" 2>/dev/null || stat -c '%a' "$ENV_FILE")"
if [[ "$perms" != "600" ]]; then
  echo "Refusing to load $ENV_FILE: mode is $perms, expected 600." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

: "${MEMORY_ADMIN_PASSWORD:?MEMORY_ADMIN_PASSWORD is not set in $ENV_FILE}"
MEMORY_ADMIN_USERNAME="${MEMORY_ADMIN_USERNAME:-admin}"
MEMORY_UI_PORT="${MEMORY_UI_PORT:-63202}"

PY="$ROOT/server/.venv/bin/python"
CLI="$ROOT/server/.venv/bin/memory"
if [[ ! -x "$PY" || ! -x "$CLI" ]]; then
  echo "Missing server venv. Run: cd server && python -m venv .venv && .venv/bin/pip install -e ." >&2
  exit 1
fi

# The admin API token is for API clients; keep it out of the server's env.
unset MEMORY_UI_ADMIN_TOKEN

exec "$PY" "$CLI" ui --host 127.0.0.1 --port "$MEMORY_UI_PORT" --no-browser
