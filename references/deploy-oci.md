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
| SSH | `ubuntu@161.118.181.5` (key auth; user is **`ubuntu`**, not `opc`) |
| App root | `/opt/memory` |
| Python venv | `/opt/memory/.venv` |
| systemd unit | `memory-ui.service` |
| Process bind | `127.0.0.1:8080` |
| Reverse proxy | Caddy → `https://llmcontext.duckdns.org` |
| Public health | `https://llmcontext.duckdns.org/api/health` |
| Secrets on host | `~ubuntu/.config/memory/` (`config.toml`, `creds.db`, `tokens.db`) |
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
```

Override connection defaults with env vars if needed:

```bash
export MEMORY_OCI_SSH=ubuntu@161.118.181.5
export MEMORY_OCI_PATH=/opt/memory
export MEMORY_OCI_GIT=/home/ubuntu/memory.git
export MEMORY_OCI_BRANCH=main
export MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
```

---

## Deploy modes

### A. Worktree sync (default, always works)

**When to use**

- Uncommitted local changes must go live
- Host has no GitHub credentials (private repo)
- Fastest path for agents mid-session

**What it does**

1. `tar` the local tree over SSH into `/opt/memory` (excludes `.venv`, `.git`, caches)
2. `pip install -e /opt/memory/server` inside the host venv
3. `systemctl restart memory-ui`
4. Curl local + public health

Equivalent manual:

```bash
cd /path/to/memory
tar czf - \
  --exclude='.venv' --exclude='.git' --exclude='__pycache__' \
  --exclude='*.pyc' --exclude='.env' --exclude='memory_mcp.egg-info' \
  . | ssh ubuntu@161.118.181.5 'cd /opt/memory && tar xzf -'

ssh ubuntu@161.118.181.5 '
  /opt/memory/.venv/bin/pip install -e /opt/memory/server -q
  sudo systemctl restart memory-ui.service
  sleep 2
  curl -fsS http://127.0.0.1:8080/api/health
'
curl -fsS https://llmcontext.duckdns.org/api/health
```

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
   │  post-receive hook
   ▼
/opt/memory   checkout -f → pip install -e → systemctl restart memory-ui
```

**One-time setup**

```bash
./scripts/deploy-oci.sh setup-git
# - installs git on the host if needed
# - creates bare repo ~/memory.git + post-receive hook
# - adds local git remote "oci" → ubuntu@161.118.181.5:/home/ubuntu/memory.git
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
/opt/memory/                 # app (code; git work tree when using mode B)
/opt/memory/.venv/           # Python env (never delete on deploy)
/home/ubuntu/memory.git/     # bare repo (mode B only)
/home/ubuntu/.config/memory/ # config.toml, creds.db, tokens.db  (0600)
/etc/systemd/system/memory-ui.service
/etc/caddy/Caddyfile         # llmcontext.duckdns.org → 127.0.0.1:8080
```

### systemd (shape only)

```ini
[Service]
User=ubuntu
WorkingDirectory=/opt/memory
Environment=MEMORY_ADMIN_USERNAME=admin
Environment=MEMORY_PUBLIC_BASE_URL=https://llmcontext.duckdns.org
Environment=MEMORY_TRUST_PROXY=1
# MEMORY_ADMIN_PASSWORD=…  (host-only; use EnvironmentFile in production)
ExecStart=/opt/memory/.venv/bin/memory ui --host 127.0.0.1 --port 8080 --no-browser
Restart=on-failure
```

Prefer:

```ini
EnvironmentFile=-/home/ubuntu/.config/memory/ui.env
```

with `ui.env` mode `0600` for the password, instead of putting secrets in the unit file.

### Useful host commands

```bash
ssh ubuntu@161.118.181.5

sudo systemctl status memory-ui
sudo systemctl restart memory-ui
sudo journalctl -u memory-ui -n 80 --no-pager

curl -fsS http://127.0.0.1:8080/api/health
curl -fsS https://llmcontext.duckdns.org/api/health
```

---

## Verification checklist (after every deploy)

1. `systemctl is-active memory-ui` → `active`
2. `curl -fsS http://127.0.0.1:8080/api/health` → `{"ok":true,...}`
3. `curl -fsS https://llmcontext.duckdns.org/api/health` → same
4. If you shipped UI: public HTML contains expected markers (e.g. Audit tab)
5. If auth is on: `GET /api/audit` without cookie → **401**
6. Smoke one mutation path only if the user asked (store/list) — avoid destructive deletes

---

## What not to do

| Don't | Why |
|---|---|
| SSH as `opc@…` | This image uses **`ubuntu`** |
| Deploy with `rsync` assuming remote has it | Host may not have `rsync`; use the script/`tar` |
| Delete `/opt/memory/.venv` | Full reinstall is slow and breaks the unit until recreated |
| Overwrite `~/.config/memory` | Wipes production Mongo/R2 creds and API tokens |
| Commit deploy secrets into the repo | Use host env / `EnvironmentFile` only |
| Rely on host `git pull` from GitHub without a deploy key | Repo may be private (GitHub API 404 anonymously) |

---

## Troubleshooting

| Symptom | Check |
|---|---|
| SSH `Permission denied (publickey)` | Use `ubuntu@`; laptop key must match instance metadata / `~/.ssh/authorized_keys` |
| Health fails after restart | `journalctl -u memory-ui -n 80`; often missing dep → re-run `pip install -e server` |
| Public 502 | Caddy up? `systemctl status caddy`; backend listening on `127.0.0.1:8080`? |
| Old UI still showing | Hard-refresh; confirm `/opt/memory/server/memory_mcp/web/static/` timestamps |
| `git push oci` rejected | Run `setup-git`; confirm remote URL and that you push to `MEMORY_OCI_BRANCH` (`main`) |
| Audit tab empty / disabled | Mongo must be configured on the host; audit writes are best-effort |

---

## Related docs

- [`setup.md`](setup.md) — Atlas + R2 credentials
- [`security.md`](security.md) — secrets, API tokens, audit trail
- [`api-tokens.md`](api-tokens.md) — Bearer tokens for LLM clients
- Host backup checklist: `scripts/backup-checklist.sh`
- Uptime probe: `scripts/uptime-check.sh`
