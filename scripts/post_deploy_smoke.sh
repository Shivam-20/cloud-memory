#!/usr/bin/env bash
# Post-deploy smoke checks for the memory UI (llmcontext.duckdns.org).
# Usage: ./post_deploy_smoke.sh [BASE_URL]
#   BASE_URL defaults to https://llmcontext.duckdns.org
# Exit 0 = all checks pass; exit 1 = at least one check failed.
# Checks mirror the manual post-deploy checklist (docs/RUNBOOK.md).
set -u

BASE="${1:-https://llmcontext.duckdns.org}"
FAIL=0
LAST_CSS_HASH=""

say()  { printf '%s\n' "$*"; }
pass() { say "PASS: $*"; }
fail() { say "FAIL: $*"; FAIL=1; }

check_code() { # url, expected_code, label
  local code
  code=$(curl -s -o /dev/null -w '%{http_code}' "$1")
  if [ "$code" = "$2" ]; then pass "$3 ($2)"; else fail "$3 (got $code, want $2)"; fi
}

check_header() { # url, header_regex, label
  if curl -s -D- -o /dev/null "$1" | grep -qiE "$2"; then pass "$3"; else fail "$3 (header not found: $2)"; fi
}

say "=== post-deploy smoke: $BASE ==="

# 1. Health
body=$(curl -s "$BASE/api/health")
if printf '%s' "$body" | grep -q '"ok"[[:space:]]*:[[:space:]]*true'; then
  pass "health body ok"
else
  fail "health body unexpected: $body"
fi
check_code "$BASE/api/health" 200 "health endpoint"

# 2. Landing page + no-cache header
check_code "$BASE/" 200 "landing page"
check_header "$BASE/" 'cache-control:[[:space:]]*no-cache,[[:space:]]*must-revalidate' "HTML no-cache header"
check_header "$BASE/" 'content-security-policy:' "CSP header present"
check_header "$BASE/" "frame-ancestors[[:space:]]+'none'" "frame-ancestors 'none'"

# 3. CSS hash — print it so deploys are trivially comparable
css_ref=$(curl -s "$BASE/" | grep -oE 'reading-room\.css\?v=[a-z0-9]+' | head -1)
if [ -n "$css_ref" ]; then
  css_file="${css_ref#*v=}"
  static_code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/static/reading-room.css?v=$css_file")
  if [ "$static_code" = "200" ]; then
    pass "deployed CSS serves (hash $css_file)"
    LAST_CSS_HASH="$css_file"
  else
    fail "deployed CSS fetch ($static_code)"
  fi
else
  fail "CSS hash reference not found in landing HTML"
fi

# 4. OAuth discovery metadata (live since rollout #2)
check_code "$BASE/.well-known/oauth-protected-resource" 200 "OAuth protected-resource metadata"
check_header "$BASE/.well-known/oauth-protected-resource" 'cache-control:[[:space:]]*no-store' "OAuth metadata no-store"
if curl -s "$BASE/.well-known/oauth-protected-resource" | grep -q '"resource"'; then
  pass "OAuth metadata resource field present"
else
  fail "OAuth metadata missing resource field"
fi

# 5. OAuth registration endpoint discipline: GET must be rejected
reg_code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/oauth/register")
if [ "$reg_code" = "405" ] || [ "$reg_code" = "400" ]; then
  pass "GET /oauth/register rejected ($reg_code; POST-only)"
else
  fail "GET /oauth/register returned $reg_code (want 405/400)"
fi

say "=== done: CSS hash $LAST_CSS_HASH ==="
if [ "$FAIL" -eq 0 ]; then say "SMOKE: ALL PASS"; else say "SMOKE: FAILURES PRESENT"; fi
exit "$FAIL"
