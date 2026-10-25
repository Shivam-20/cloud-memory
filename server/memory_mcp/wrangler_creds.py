"""Discover Cloudflare credentials from a local Wrangler login.

``CF_API_TOKEN`` / ``CLOUDFLARE_API_TOKEN`` hijack Wrangler (deprecated) and
often hold an R2 dashboard token that cannot list buckets or run Workers AI.
Discovery therefore prefers a *clean* environment (Wrangler OAuth from
``wrangler login``) and only falls back to those env vars if OAuth is missing.

R2 S3 access keys are never inferred from OAuth — the S3 API needs a dedicated
R2 token. This module fills Workers AI account + token, and reports whether
R2 is enabled on the Wrangler account.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence

from .config import Config

CF_API = "https://api.cloudflare.com/client/v4"
# These steal `wrangler whoami` / `wrangler auth token` away from `wrangler login`.
_ENV_TOKEN_KEYS = ("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN")
_ENV_HIJACK_KEYS = _ENV_TOKEN_KEYS + ("CLOUDFLARE_API_KEY", "CF_API_KEY")
_UA = "memory-wrangler-creds/1.0"
_CACHE_TTL_S = 60.0
_cache: Dict[tuple, tuple[float, "WranglerDiscovery"]] = {}


def _cache_key(probe: bool) -> tuple:
    # Env token overrides change what wrangler reports; a stale entry must
    # not survive CF_API_TOKEN being set/unset mid-process.
    return (probe, tuple(sorted(env_token_overrides())))


@dataclass
class WranglerAccount:
    id: str
    name: str = ""
    r2_status: str = "unknown"  # ok | disabled | auth | error | unknown
    r2_buckets: List[str] = field(default_factory=list)
    r2_detail: str = ""
    ai_status: str = "unknown"  # ok | auth | error | unknown
    ai_dims: Optional[int] = None
    ai_detail: str = ""


@dataclass
class WranglerDiscovery:
    wrangler_path: str = ""
    logged_in: bool = False
    auth_type: str = ""
    email: str = ""
    token_type: str = ""  # oauth | api_token | ""
    token: str = ""
    env_overrides: List[str] = field(default_factory=list)
    env_token_kind: str = ""  # oauth | account_token | api_token | ""
    used_clean_env: bool = True
    accounts: List[WranglerAccount] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.logged_in and bool(self.token) and not self.error

    def account_with_ai(self) -> Optional[WranglerAccount]:
        for a in self.accounts:
            if a.ai_status == "ok":
                return a
        return None

    def account_with_r2(self) -> Optional[WranglerAccount]:
        for a in self.accounts:
            if a.r2_status == "ok":
                return a
        return None

    def public_dict(self) -> Dict[str, Any]:
        """JSON-safe view with secrets stripped."""
        return {
            "wrangler_path": self.wrangler_path,
            "logged_in": self.logged_in,
            "auth_type": self.auth_type,
            "email": self.email,
            "token_type": self.token_type,
            "token_set": bool(self.token),
            "token_len": len(self.token),
            "env_overrides": list(self.env_overrides),
            "env_token_kind": self.env_token_kind,
            "used_clean_env": self.used_clean_env,
            "error": self.error,
            "accounts": [
                {
                    "id": a.id,
                    "name": a.name,
                    "r2_status": a.r2_status,
                    "r2_buckets": a.r2_buckets,
                    "r2_detail": a.r2_detail,
                    "ai_status": a.ai_status,
                    "ai_dims": a.ai_dims,
                    "ai_detail": a.ai_detail,
                }
                for a in self.accounts
            ],
        }


def token_kind(token: str) -> str:
    """Classify a Cloudflare secret without calling the verify API."""
    t = (token or "").strip()
    if t.startswith("cfoat_"):
        return "oauth"
    if t.startswith("cfat_"):
        return "account_token"
    if t:
        return "api_token"
    return ""


def env_token_overrides() -> List[str]:
    return [k for k in _ENV_HIJACK_KEYS if os.environ.get(k)]


def env_token_kind() -> str:
    for k in _ENV_TOKEN_KEYS:
        kind = token_kind(os.environ.get(k) or "")
        if kind:
            return kind
    return ""


def find_wrangler() -> str:
    return shutil.which("wrangler") or ""


def _clean_env() -> Dict[str, str]:
    env = os.environ.copy()
    for k in _ENV_HIJACK_KEYS:
        env.pop(k, None)
    return env


def _run_wrangler(
    args: Sequence[str],
    *,
    wrangler: str,
    clean: bool,
    timeout: int = 45,
) -> subprocess.CompletedProcess:
    env = _clean_env() if clean else os.environ.copy()
    return subprocess.run(
        [wrangler, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def _parse_json(stdout: str) -> Any:
    text = (stdout or "").strip()
    if not text:
        raise ValueError("empty wrangler stdout")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start : end + 1])
        raise


def _cf_json(path: str, token: str, *, payload: Optional[Dict[str, Any]] = None) -> tuple[int, Dict[str, Any]]:
    url = CF_API + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": _UA,
    }
    method = "GET"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            body = json.loads(raw) if raw else {}
            return resp.status, body if isinstance(body, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"raw": raw[:300]}
        return exc.code, body if isinstance(body, dict) else {}


def _probe_account(acct: WranglerAccount, token: str) -> None:
    code, body = _cf_json(f"/accounts/{acct.id}/r2/buckets", token)
    errs = body.get("errors") or []
    err0 = errs[0] if errs and isinstance(errs[0], dict) else {}
    ec = err0.get("code")
    msg = str(err0.get("message") or "")
    if code == 200 and body.get("success") is not False:
        buckets = body.get("result") or []
        if isinstance(buckets, dict):
            buckets = buckets.get("buckets") or []
        names = []
        if isinstance(buckets, list):
            for b in buckets:
                if isinstance(b, dict) and b.get("name"):
                    names.append(str(b["name"]))
                elif isinstance(b, str):
                    names.append(b)
        acct.r2_status = "ok"
        acct.r2_buckets = names
    elif ec == 10042 or "enable R2" in msg:
        acct.r2_status = "disabled"
        acct.r2_detail = msg or "R2 is not enabled on this account"
    elif code in (401, 403):
        acct.r2_status = "auth"
        acct.r2_detail = msg or f"HTTP {code}"
    else:
        acct.r2_status = "error"
        acct.r2_detail = msg or f"HTTP {code}"

    code, body = _cf_json(
        f"/accounts/{acct.id}/ai/run/@cf/baai/bge-base-en-v1.5",
        token,
        payload={"text": ["memory wrangler probe"]},
    )
    if code == 200 and body.get("success") is not False:
        data = (body.get("result") or {}).get("data") or []
        acct.ai_status = "ok"
        if data and isinstance(data, list) and data[0]:
            acct.ai_dims = len(data[0])
    elif code in (401, 403):
        acct.ai_status = "auth"
        err0 = (body.get("errors") or [{}])[0]
        acct.ai_detail = str(err0.get("message") or f"HTTP {code}") if isinstance(err0, dict) else f"HTTP {code}"
    else:
        acct.ai_status = "error"
        acct.ai_detail = f"HTTP {code}"


def discover(*, probe: bool = True, use_cache: bool = True) -> WranglerDiscovery:
    """Run wrangler whoami + auth token, optionally probe R2 and Workers AI."""
    now = time.monotonic()
    if use_cache:
        hit = _cache.get(_cache_key(probe))
        if hit is not None and (now - hit[0]) < _CACHE_TTL_S:
            return hit[1]

    d = WranglerDiscovery(
        env_overrides=env_token_overrides(),
        env_token_kind=env_token_kind(),
    )
    path = find_wrangler()
    if not path:
        d.error = "wrangler CLI not found on PATH"
        return d
    d.wrangler_path = path

    # Prefer OAuth (clean env). Env API tokens often are R2-only and steal whoami.
    who = None
    token_blob = None
    last_err = ""
    for clean in (True, False):
        try:
            who_p = _run_wrangler(["whoami", "--json"], wrangler=path, clean=clean)
        except (OSError, subprocess.TimeoutExpired) as exc:
            last_err = str(exc)
            continue
        if who_p.returncode != 0:
            lines = (who_p.stderr or who_p.stdout or "").strip().splitlines()
            last_err = lines[-1] if lines else f"wrangler whoami exit {who_p.returncode}"
            continue
        try:
            who = _parse_json(who_p.stdout)
        except (ValueError, json.JSONDecodeError) as exc:
            last_err = f"whoami json: {exc}"
            continue
        tok_p = _run_wrangler(["auth", "token", "--json"], wrangler=path, clean=clean)
        if tok_p.returncode == 0:
            try:
                token_blob = _parse_json(tok_p.stdout)
            except (ValueError, json.JSONDecodeError):
                token_blob = {"token": (tok_p.stdout or "").strip(), "type": "unknown"}
        d.used_clean_env = clean
        break

    if who is None:
        d.error = last_err or "wrangler whoami failed (run `wrangler login`)"
        return d

    d.logged_in = bool(who.get("loggedIn", True))
    d.auth_type = str(who.get("authType") or "")
    d.email = str(who.get("email") or "")
    for row in who.get("accounts") or []:
        if isinstance(row, dict) and row.get("id"):
            d.accounts.append(
                WranglerAccount(id=str(row["id"]), name=str(row.get("name") or ""))
            )
    if token_blob:
        d.token = str(token_blob.get("token") or "")
        d.token_type = str(token_blob.get("type") or "")
    if not d.logged_in:
        d.error = "wrangler is not logged in (run `wrangler login`)"
        return d
    if not d.token:
        d.error = "wrangler auth token returned empty (try `wrangler login`)"
        return d

    if probe and d.token:
        for acct in d.accounts:
            _probe_account(acct, d.token)

    if use_cache:
        _cache[_cache_key(probe)] = (time.monotonic(), d)
    return d


def clear_cache() -> None:
    _cache.clear()


def fill_config(
    cfg: Config,
    disc: Optional[WranglerDiscovery] = None,
    *,
    replace_token: bool = False,
) -> Config:
    """In-memory fill of Workers AI fields from Wrangler. Does not save.

    ``replace_token`` overwrites a token/account already present (used when
    ``CF_API_TOKEN`` is an R2 dashboard token that hijacks Workers AI).
    """
    disc = disc or discover(probe=False)
    if not disc.ok:
        return cfg
    ai = disc.account_with_ai()
    acct = ai or (disc.accounts[0] if disc.accounts else None)
    updates: Dict[str, Any] = {}
    if disc.token and (replace_token or not cfg.cf_api_token):
        updates["cf_api_token"] = disc.token
    if acct and (replace_token or not cfg.cf_account_id):
        updates["cf_account_id"] = acct.id
    if (cfg.embedding_provider or "none").strip().lower() == "none" and acct:
        updates["embedding_provider"] = "cloudflare"
    if not updates:
        return cfg
    return replace(cfg, **updates)


def apply_to_config(
    cfg: Config,
    disc: Optional[WranglerDiscovery] = None,
    *,
    save_token: bool = False,
    fill_r2: bool = False,
) -> Config:
    """Persistable Wrangler fields. OAuth tokens expire; default is not to save them."""
    disc = disc or discover()
    if not disc.ok:
        return cfg
    ai = disc.account_with_ai()
    acct = ai or (disc.accounts[0] if disc.accounts else None)
    updates: Dict[str, Any] = {}
    if acct:
        updates["cf_account_id"] = acct.id
    if ai:
        updates["embedding_provider"] = "cloudflare"
        updates["embedding_model"] = cfg.embedding_model or "@cf/baai/bge-base-en-v1.5"
        updates["embedding_dims"] = int(ai.ai_dims or cfg.embedding_dims or 768)
    if save_token and disc.token:
        updates["cf_api_token"] = disc.token
    if fill_r2:
        r2 = disc.account_with_r2()
        if r2 and not cfg.r2_account_id:
            updates["r2_account_id"] = r2.id
            updates["r2_endpoint"] = f"https://{r2.id}.r2.cloudflarestorage.com"
            if "llm-memory" in r2.r2_buckets:
                updates["r2_bucket"] = "llm-memory"
            elif r2.r2_buckets:
                updates["r2_bucket"] = r2.r2_buckets[0]
    if not updates:
        return cfg
    return replace(cfg, **updates)
