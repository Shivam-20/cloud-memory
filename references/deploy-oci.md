# Deploy memory web UI to OCI

Agent-oriented guide for deploying this repo to the production host on
**Oracle Cloud Infrastructure (OCI)**.

Use this when the user says **deploy**, **push to OCI**, **update production**,
or **ship the web UI**.

---

## Production map (do not invent hosts)

| Item | Value |
|---|---|
| OCI instance | `a1-watcher` (Ubuntu 24.04, region `ap-mumbai-1`) |
| SSH | `ubuntu@100.78.111.76` (Tailscale; public `:22` is REJECT). Legacy public IP `161.118.181.5` |
| App root | `/opt/memory` (`current` symlink → a release) |
| Releases | `/opt/memory-releases/<release-id>` (code + its own `.venv`) |
| Service path | `/opt/memory/current` (stable symlink the unit must use) |
| systemd unit | `memory-ui.service` |
| Process bind | `127.0.0.1:8080` |
| Reverse proxy | Caddy → `https://llmcontext.duckdns.org` |
| Public readiness | `https://llmcontext.duckdns.org/api/ready` |
| Secrets on host | `~ubuntu/.config/memory/` (`config.toml`, `creds.db`, `local-ui.env`); users, API tokens, OAuth and webhooks live in Mongo |
| Admin auth | `MEMORY_ADMIN_*` in the systemd unit (or `EnvironmentFile`) |

**Never** commit, log, or paste admin passwords, Mongo URIs, or R2 keys.
**Never** rsync/tar over `~/.config/memory` from a laptop unless explicitly asked.

---

## Preferred commands (agents)

From the **repo root** on a machine that can SSH to the host:

```bash
# 1) Ship the current local worktree (no GitHub access needed on the host)
./scripts/deploy-oci.sh sync

# 2) Or: git flow — push branch to the host and let the post-receive hook deploy
./scripts/deploy-oci.sh setup-git    # one-time on the host + local remote
./scripts/deploy-oci.sh push         # git push oci HEAD:<branch>

# 3) Smoke-check production
./scripts/deploy-oci.sh status

# 4) Preview every command without SSH, install, or restart
MEMORY_DEPLOY_DRY_RUN=1 ./scripts/deploy-oci.sh sync
```

Override connection defaults with env vars if needed:

```bash
export MEMORY_OCI_SSH=ubuntu@100.78.111.76
export MEMORY_OCI_PATH=/opt/memory
export MEMORY_OCI_RELEASES=/opt/memory-releases
export MEMORY_OCI_CURRENT=/opt/memory/current
export MEMORY_OCI_GIT=/home/ubuntu/memory.git
export MEMORY_OCI_BRANCH=main
export MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
export MEMORY_DEPLOY_SMOKE_TOKEN=<temp-token>   # optional CRUD smoke
```

---

## Deploy modes

### A. Worktree sync (default, always works)

**When to use**

- Uncommitted local changes must go live
- Host has no GitHub credentials (private repo)
- Fastest path for agents mid-session

**What it does**

1. `tar` the local tree over SSH into `/opt/memory-releases/<release-id>`
   (excludes `.venv`, `.git`, caches)
2. Install `<release>/server` into the release's own `.venv`
3. Preflight import `from memory_mcp.web.app import app`
4. Atomically repoint `/opt/memory/current` → the new release
5. `systemctl restart memory-ui`, poll `/api/ready`, optional CRUD smoke
6. On failure: repoint to the previous release, restart, re-verify, exit nonzero

Equivalent manual:

```bash
release=/opt/memory-releases/$(date -u +%Y%m%d-%H%M%S)
cd /path/to/memory
tar czf - \
  --exclude='.venv' --exclude='.git' --exclude='__pycache__' \
  --exclude='*.pyc' --exclude='.env' --exclude='memory_mcp.egg-info' \
  . | ssh ubuntu@100.78.111.76 "mkdir -p '$release' && tar xzf - -C '$release'"

ssh ubuntu@100.78.111.76 "
  '$release/scripts/deploy-oci.sh' host-release '$release'
"
curl -fsS https://llmcontext.duckdns.org/api/ready
```

`host-release` refuses to run when `memory-ui.service` does not reference
`/opt/memory/current` — updating the symlink would otherwise be a silent
no-op. Migrate the unit first (see **systemd** below; override only with
`MEMORY_DEPLOY_ALLOW_UNMIGRATED_UNIT=1`).

### B. Git push-to-deploy (preferred for released work)

**When to use**

- Changes are committed (and ideally also on GitHub)
- You want a repeatable “push branch → production” flow
- You do **not** want the host to pull a private GitHub repo

**Topology**

```
laptop (this repo)
   │  git push oci HEAD:main
   ▼
ubuntu@a1-watcher:/home/ubuntu/memory.git   (bare)
   │  post-receive hook: git archive → /opt/memory-releases/<ts>-<sha>
   ▼
/opt/memory/current → release   (pip install → restart → /api/ready → rollback on failure)
```

**One-time setup**

```bash
./scripts/deploy-oci.sh setup-git
# - installs git on the host if needed
# - creates bare repo ~/memory.git + post-receive hook
# - adds local git remote "oci" → ubuntu@100.78.111.76:/home/ubuntu/memory.git
# - auto-pushes only if the worktree is clean; otherwise use sync first
```

**Every deploy**

```bash
# optional: also update GitHub
git push origin <branch>

# deploy this commit to OCI
./scripts/deploy-oci.sh push
# or: git push oci HEAD:main
```

Default deploy branch on the host is **`main`** (`MEMORY_OCI_BRANCH`).
Only pushes to that branch name trigger the hook; other refs are ignored.

---

## Staged release lifecycle

Both modes call the release's own `scripts/deploy-oci.sh host-release <dir>`:

1. **Preflight** — require `<dir>/server/memory_mcp/__init__.py`; require the
   unit to reference `$MEMORY_OCI_CURRENT`.
2. **Install** — `python3 -m venv <dir>/.venv` (first deploy of that release)
   then `pip install -q <dir>/server` into it. Releases never share a venv.
3. **Import check** — `<dir>/.venv/bin/python -c "from memory_mcp.web.app import app"`.
4. **Activate** — `ln -sfn <dir> $CURRENT.next && mv -Tf $CURRENT.next $CURRENT`
   (atomic rename; reads of `current` never see a half-written link).
5. **Restart + readiness** — `systemctl restart memory-ui`, then poll
   `http://127.0.0.1:8080/api/ready` (dependency-aware) 20 × 1 s.
6. **Smoke** — if `MEMORY_DEPLOY_SMOKE_TOKEN` (or a token file) is provided:
   `POST /api/memories` → `GET` → `DELETE` with `Bearer`. Without a token the
   probe is skipped with a warning (there is no CLI token-create path; the
   token must already exist).
7. **Rollback** — readiness or smoke failure repoints `current` to the
   previous release, restarts, waits for readiness, and exits nonzero.

Any failure after activation leaves the previous release live. Inspect
`/opt/memory-releases` and `readlink -f /opt/memory/current` to see history.
Old releases are safe to delete — except the one `current` points at.

---

## Recommended agent git flow

```text
1. Implement + test locally (pytest under server/)
2. Commit on a feature branch
3. git push origin <branch>          # backup / PR on GitHub
4. ./scripts/deploy-oci.sh push      # if git remote "oci" exists
   OR
   ./scripts/deploy-oci.sh sync      # if uncommitted / no oci remote yet
5. ./scripts/deploy-oci.sh status
6. Tell the user the public URL + what changed
```

| Situation | Command |
|---|---|
| Dirty worktree, need live now | `./scripts/deploy-oci.sh sync` |
| Clean commit, git remote `oci` ready | `./scripts/deploy-oci.sh push` |
| First time on a new laptop | `./scripts/deploy-oci.sh setup-git` then `push` |
| Only check prod | `./scripts/deploy-oci.sh status` |

---

## Host layout

```
/opt/memory/current → /opt/memory-releases/<id>   # stable service path (symlink)
/opt/memory-releases/<id>/                        # code + its own .venv
/home/ubuntu/memory.git/                          # bare repo (mode B only)
/home/ubuntu/.config/memory/                      # config.toml, creds.db  (0600)
/etc/systemd/system/memory-ui.service
/etc/caddy/Caddyfile                              # llmcontext.duckdns.org → 127.0.0.1:8080
```

### systemd (shape only)

```ini
[Service]
User=ubuntu
WorkingDirectory=/opt/memory/current
Environment=MEMORY_ADMIN_USERNAME=admin
Environment=MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
Environment=MEMORY_TRUST_PROXY=1
# MEMORY_ADMIN_PASSWORD=…  (host-only; use EnvironmentFile in production)
# MEMORY_TOKEN_PEPPER=<openssl rand -hex 32>  (host-only; live via drop-in
#   /etc/systemd/system/memory-ui.service.d/10-pepper.conf, set 2026-11-30)
ExecStart=/opt/memory/current/.venv/bin/memory ui --host 127.0.0.1 --port 8080 --no-browser
Restart=on-failure
```

Both `WorkingDirectory` and `ExecStart` must go through `current`; otherwise
`host-release` refuses to deploy.

Prefer:

```ini
EnvironmentFile=-/home/ubuntu/.config/memory/ui.env
```

with `ui.env` mode `0600` for the password, instead of putting secrets in the unit file.

### Useful host commands

```bash
ssh ubuntu@100.78.111.76

sudo systemctl status memory-ui
sudo systemctl restart memory-ui
sudo journalctl -u memory-ui -n 80 --no-pager

curl -fsS http://127.0.0.1:8080/api/health   # liveness only
curl -fsS http://127.0.0.1:8080/api/ready    # Mongo + R2 (503 when degraded)
readlink -f /opt/memory/current              # active release
```

### One-time: SQLite stores → Mongo

API tokens (+ daily usage), webhooks (`tokens.db`) and OAuth clients, codes,
tokens and consents (`oauth.db`) now live in Mongo next to the memories.
`creds.db` stays on disk because it holds the Mongo URI. The server imports a
leftover `tokens.db` / `oauth.db` on first use and renames it
`*.migrated-to-mongo`; a table is imported only while its collection is empty.
For the first deploy that ships this:

```bash
ssh ubuntu@100.78.111.76
tar czf ~/memory-sqlite-$(date +%Y%m%d).tgz -C ~/.config/memory tokens.db oauth.db
/opt/memory/current/.venv/bin/memory migrate-sqlite --dry-run   # after the new release is current
/opt/memory/current/.venv/bin/memory migrate-sqlite             # or let the service do it on first request
```

Rollback to an older release: rename `tokens.db.migrated-to-mongo` /
`oauth.db.migrated-to-mongo` back. Tokens or OAuth grants created after the
migration exist only in Mongo.

---

## Verification checklist (after every deploy)

1. `systemctl is-active memory-ui` → `active`
2. `curl -fsS http://127.0.0.1:8080/api/ready` → `{"ok":true,...}`
3. `curl -fsS https://llmcontext.duckdns.org/api/ready` → same
4. `readlink -f /opt/memory/current` → the release you just installed
5. If you shipped UI: public HTML contains expected markers (e.g. Audit tab)
6. If auth is on: `GET /api/audit` without cookie → **401**
7. Authenticated smoke only when a temporary token was provided; it creates
   and deletes its own memory (never touches existing data)

---

## What not to do

| Don't | Why |
|---|---|
| SSH as `opc@…` | This image uses **`ubuntu`** |
| Deploy with `rsync` assuming remote has it | Host may not have `rsync`; use the script/`tar` |
| Edit files under a release or `current/` in place | Releases are immutable snapshots; ship a new release |
| Delete `/opt/memory/current` or its target release | The unit starts from `current`; rollback depends on history |
| Overwrite `~/.config/memory` | Wipes production Mongo/R2 creds |
| Commit deploy secrets into the repo | Use host env / `EnvironmentFile` only |
| Rely on host `git pull` from GitHub without a deploy key | Repo may be private (GitHub API 404 anonymously) |

---

## Troubleshooting

| Symptom | Check |
|---|---|
| SSH `Permission denied (publickey)` | Use `ubuntu@` over Tailscale (public `:22` is REJECT); laptop key must match instance metadata / `~/.ssh/authorized_keys` |
| `host-release` exits “does not reference /opt/memory/current” | Migrate `WorkingDirectory`/`ExecStart` in the unit to the `current` symlink, `daemon-reload`, re-run |
| Readiness fails after restart | `journalctl -u memory-ui -n 80`; `/api/ready` says which dependency (`mongo_unavailable` / `r2_unavailable`); `readlink -f /opt/memory/current` shows what was activated |
| Deploy rolled back | The previous release is live again; reproduce the import/preflight locally, fix, ship a new release |
| Public 502 | Caddy up? `systemctl status caddy`; backend listening on `127.0.0.1:8080`? |
| Old UI still showing | Hard-refresh; `/` cache-busts `?v=` per release — confirm `current` points at the new release |
| `git push oci` rejected | Run `setup-git`; confirm remote URL and that you push to `MEMORY_OCI_BRANCH` (`main`) |
| Audit tab empty / disabled | Mongo must be configured on the host; audit writes are best-effort |

---

## Related docs

- [`setup.md`](setup.md) — Atlas + R2 credentials
- [`security.md`](security.md) — secrets, API tokens, audit trail
- [`api-tokens.md`](api-tokens.md) — Bearer tokens for LLM clients
- Host backup checklist: `scripts/backup-checklist.sh`
- Uptime probe: `scripts/uptime-check.sh`
