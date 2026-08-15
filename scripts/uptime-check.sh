#!/usr/bin/env bash
# Lightweight uptime check for the public memory UI.
# Cron example (on any host with curl):
#   */5 * * * * /path/to/uptime-check.sh >> ~/.local/share/memory-uptime.log 2>&1
set -euo pipefail

BASE="${MEMORY_PUBLIC_BASE_URL:-https://llmcontext.duckdns.org}"
URL="${BASE%/}/api/health"
CODE=$(curl -fsS -o /tmp/memory-health.json -w "%{http_code}" --max-time 15 "$URL" || echo "000")
BODY=$(cat /tmp/memory-health.json 2>/dev/null || true)
TS=$(date -Is)
if [[ "$CODE" == "200" ]] && echo "$BODY" | grep -q '"ok"[[:space:]]*:[[:space:]]*true'; then
  echo "$TS OK $URL"
  exit 0
fi
echo "$TS FAIL code=$CODE url=$URL body=$BODY" >&2
exit 1
