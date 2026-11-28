# Memory repo — finish hardening

**Repo:** [Shivam-20/memory](https://github.com/Shivam-20/memory)  
**Target branch:** `fix/store-and-app-hardening`  
**PR:** https://github.com/Shivam-20/memory/pull/2  
**Date:** 2026-09-05

This is the remaining work to close the security/store audit. Auth/CI/schema/tests are already on the branch. Three files still live only in the Grok workspace and must be copied locally, then pushed.

---

## Goal

Ship one PR that:

1. Refuses public bind without `MEMORY_ADMIN_PASSWORD`
2. Compares passwords without `compare_digest` length errors
3. Returns **401** / **429** on login failure
4. Honours `X-Forwarded-*` only when `MEMORY_TRUST_PROXY=1`
5. Gates `/docs` when auth is on (unless `MEMORY_PUBLIC_DOCS=1`)
6. Rejects invalid type/scope and bad/duplicate ids
7. Escapes regex search fallback
8. Restores previous R2 body if Mongo update fails
9. Quotes YAML frontmatter so titles/tags with `:` and `,` round-trip
10. Has CI (`pytest`) green on the branch

---

## Already on `fix/store-and-app-hardening`

| Path | Status |
|---|---|
| `.github/workflows/test.yml` | Done |
| `server/memory_mcp/web/auth.py` | Done |
| `server/memory_mcp/web/run.py` | Done |
| `server/memory_mcp/schema.py` | Done (quoted frontmatter) |
| `server/tests/test_auth_hardening.py` | Done |
| `server/tests/test_store_hardening.py` | Done (will fail until `store.py` lands) |
| `server/tests/test_store.py` | Done (`invalid type` now expects `StoreError`) |

PR #1 (`fix/security-and-store`) is a subset. Close it after #2 is merged.

---

## Still local — copy these three files

Source (Grok workspace):

```text
/home/workdir/artifacts/memory-patches/store.py
/home/workdir/artifacts/memory-patches/app.py
/home/workdir/artifacts/memory-patches/security.md
```

Destination in the repo:

```text
server/memory_mcp/store.py
server/memory_mcp/web/app.py
references/security.md
```

### What each file changes

**`store.py`**

- `StoreError` on invalid `type` / `scope` (no silent coerce to `note` / `global`)
- `_validate_id`: `^[A-Za-z0-9_-]{1,64}$`, reject duplicates
- `_safe_regex`: `re.escape` + 200-char cap on `$text` fallback
- `update`: snapshot previous R2 body; restore it if Mongo `$set` fails

**`app.py`**

- Login: `JSONResponse` **401** + `record_login_failure`
- After 5 failures / 15 minutes / IP: **429**
- `_request_base_url`: use `X-Forwarded-Host` / `Proto` only if `auth.trust_proxy()`
- Prefer `MEMORY_PUBLIC_BASE_URL` when set
- Docs/OpenAPI require a session when auth is on unless `MEMORY_PUBLIC_DOCS=1`
- Audit event on `/api/config/raw`

**`security.md`**

- Bind policy, trust-proxy, public-docs, session secret, regex fallback

---

## Git steps (do this on your machine)

The GitHub file API from the Grok session cannot upload 26–45 KB files. Use git locally.

```bash
cd /path/to/memory
git fetch origin
git checkout fix/store-and-app-hardening
git pull origin fix/store-and-app-hardening

# copy the three files into place, then:
git add server/memory_mcp/store.py \
        server/memory_mcp/web/app.py \
        references/security.md
git commit -m "fix: store consistency, login 401/429, trust-proxy"
git push origin fix/store-and-app-hardening
```

Merge **PR #2** into `master` after CI is green. Close **PR #1**.

---

## Verify

### Local

```bash
cd server
pip install -e ".[test]"
pytest -q
```

Must pass:

- `test_invalid_type_raises`
- `test_invalid_scope_raises`
- `test_duplicate_memory_id_raises`
- `test_bad_memory_id_rejected`
- `test_search_regex_specials_do_not_error`
- `test_frontmatter_quotes_colon_and_comma_tags`
- `test_compare_digest_different_username_length`
- `test_assert_bind_allowed`
- `test_login_wrong_password_is_401` → status **401** (not 200)

### GitHub

Action `pytest` on PR #2 = success.  
GitGuardian may flag dummy passwords in tests (`secretpw`) — ignore or exclude fixtures.

---

## Deploy (OCI / llmcontext.duckdns.org)

Pull merged `master`, set env, restart.

Required:

```bash
MEMORY_ADMIN_PASSWORD=…          # enables auth; required for 0.0.0.0
MEMORY_ADMIN_USERNAME=admin
MEMORY_TRUST_PROXY=1             # only behind the real reverse proxy
MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
MEMORY_SESSION_SECRET=…          # random 32+ chars; pepper for session HMAC
```

Optional:

```bash
MEMORY_PUBLIC_DOCS=1             # leave unset to keep /docs behind login
```

Start via `python -m memory_mcp.web.run --host 0.0.0.0 --port …` so `assert_bind_allowed` runs. A raw `uvicorn` command does **not** call that guard — password must still be set.

### Smoke

```bash
curl -sI https://llmcontext.duckdns.org/api/memories | head -1
# expect 401 without cookie

curl -s -o /dev/null -w '%{http_code}\n' \
  -H 'content-type: application/json' \
  -d '{"username":"admin","password":"wrong"}' \
  https://llmcontext.duckdns.org/api/login
# expect 401; sixth rapid failure from same IP → 429
```

---

## Out of scope (follow-up, not this PR)

*(nothing open — the items below were the original follow-up list)*

### Closed since (2026-11-28, `591500d` + `f748fae`)

- ~~HTML sanitizer on rendered memory bodies (XSS)~~ — client-side
  `sanitizeHtml()` allowlist as the last step of `renderMarkdown`, plus CSP /
  nosniff / Referrer-Policy on the SPA shell (`tests/test_ui_security.py`).
- ~~Pepper / salted hashes for API tokens~~ — PBKDF2-HMAC-SHA256 (200k iters,
  per-token salt, optional `MEMORY_TOKEN_PEPPER`); legacy SHA-256 rows verify
  and lazily rewrite on first successful use (`references/security.md`).
- ~~Scope-as-ACL~~ — per-token `scope_acl` flag (default off) enforces the
  memory `scope` field as a boundary via `access.py`
  (`rd/http-metadata-scoped-tokens.md` addendum).
- ~~Bind guard inside a raw `uvicorn` entrypoint~~ — the app cannot see the
  bind host, so `auth_middleware` denies non-loopback clients while
  `MEMORY_ADMIN_PASSWORD` is unset (open mode stays localhost-only;
  `tests/test_ui_security.py::test_open_mode_*`).

---

## Done when

- [ ] Three files copied and pushed to `fix/store-and-app-hardening`
- [ ] `pytest` green locally and on GitHub
- [ ] PR #2 merged, PR #1 closed
- [ ] Host env vars set and process restarted
- [ ] Unauthenticated `/api/memories` → 401
- [ ] Bad login → 401; repeated failures → 429
- [ ] `/docs` gated unless `MEMORY_PUBLIC_DOCS=1`
