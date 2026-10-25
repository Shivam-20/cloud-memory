"""Embeddings for semantic search — Cloudflare Workers AI (``@cf/baai/bge-*``).

Provider "none" (config) disables this entirely; the store then behaves exactly
as before. Vectors are stored in the existing ``embedding`` index field and
ranked in-app by cosine (no Atlas M10+ / Vectorize needed at this scale).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence

from .config import Config

CF_API = "https://api.cloudflare.com/client/v4"


class EmbeddingError(RuntimeError):
    """Raised when the embedding provider fails (carries Cloudflare's message)."""


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity; 0.0 on empty / mismatched / zero vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / ((na ** 0.5) * (nb ** 0.5))


def _cf_detail(payload: Any) -> str:
    """Extract Cloudflare's ``errors[].message`` (+code) from a response body."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = json.loads(bytes(payload).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return ""
    if not isinstance(payload, dict):
        return ""
    parts: List[str] = []
    for err in payload.get("errors") or []:
        if isinstance(err, dict):
            msg = str(err.get("message") or "").strip()
            code = err.get("code")
            if msg:
                parts.append(f"{msg}" + (f" (code {code})" if code else ""))
        elif err:
            parts.append(str(err))
    return "; ".join(parts)


def _request(
    url: str, token: str, *, payload: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Call the Cloudflare API, surfacing its error body on failure."""
    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        # workers.dev returns 1010/403 for the default Python-urllib UA.
        "User-Agent": "memory-embed/1.0",
    }
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = _cf_detail(exc.read())
        raise EmbeddingError(
            f"HTTP {exc.code} {exc.reason}" + (f" — {detail}" if detail else "")
        ) from exc
    except urllib.error.URLError as exc:
        raise EmbeddingError(f"Network error: {exc.reason}") from exc
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingError(f"Invalid JSON from Cloudflare: {exc}") from exc
    if isinstance(body, dict) and body.get("success") is False:
        raise EmbeddingError(_cf_detail(body) or "Cloudflare reported failure")
    return body if isinstance(body, dict) else {}


class CloudflareEmbedder:
    """Embeddings via Cloudflare Workers AI."""

    def __init__(self, cfg: Config):
        self._account = cfg.embedding_account_id
        self._token = cfg.cf_api_token
        self._model = cfg.embedding_model
        self._dims = int(cfg.embedding_dims or 768)
        self._run_url = (getattr(cfg, "cf_ai_run_url", "") or "").strip()

    def embed(self, texts: List[str]) -> List[List[float]]:
        try:
            return self._embed_once(list(texts))
        except EmbeddingError as exc:
            if self._run_url or ("401" not in str(exc) and "403" not in str(exc)):
                raise
            if not self._refresh_from_wrangler():
                raise
            return self._embed_once(list(texts))

    def _embed_once(self, texts: List[str]) -> List[List[float]]:
        url = self._run_url or (
            f"{CF_API}/accounts/{self._account}/ai/run/{self._model}"
        )
        body = _request(url, self._token, payload={"text": texts})
        vecs = (body.get("result") or {}).get("data") or []
        out = [[float(x) for x in v] for v in vecs]
        if not out:
            raise EmbeddingError(
                "Cloudflare returned no embedding data (check the model name)."
            )
        if len(out[0]) != self._dims:
            raise ValueError(
                f"embedding dims {len(out[0])} != configured {self._dims}"
            )
        return out

    def _refresh_from_wrangler(self) -> bool:
        """Replace a failing env/saved token with Wrangler OAuth (once)."""
        try:
            from .wrangler_creds import clear_cache, discover

            clear_cache()
            disc = discover(probe=False, use_cache=False)
        except Exception:  # noqa: BLE001
            return False
        if not disc.ok:
            return False
        ai = disc.account_with_ai()
        acct = (ai.id if ai else None) or (
            disc.accounts[0].id if disc.accounts else self._account
        )
        if not disc.token:
            return False
        self._token = disc.token
        if acct:
            self._account = acct
        return True

    def embed_one(self, text: str) -> List[float]:
        return self.embed([text])[0]

    def token_status(self) -> str:
        """'valid' | 'invalid' | 'unknown' | 'oauth' — via Cloudflare's token verify API.

        User API tokens verify at ``/user/tokens/verify``. Account-owned tokens
        (including R2 dashboard tokens) return 401 there even when active; those
        verify at ``/accounts/{id}/tokens/verify``. Wrangler OAuth (``cfoat_``)
        is rejected by both verify endpoints even when Workers AI succeeds.
        """
        if (self._token or "").startswith("cfoat_"):
            return "oauth"
        try:
            _request(f"{CF_API}/user/tokens/verify", self._token)
            return "valid"
        except EmbeddingError as exc:
            user_err = str(exc)
            if self._account:
                try:
                    _request(
                        f"{CF_API}/accounts/{self._account}/tokens/verify",
                        self._token,
                    )
                    return "valid"
                except EmbeddingError as acc_exc:
                    if "401" in str(acc_exc) and "401" in user_err:
                        return "invalid"
                    if "401" in str(acc_exc) or "403" in str(acc_exc):
                        # User-token 401 + account-token auth error still means
                        # the secret is not a usable Workers AI credential.
                        return "invalid" if "401" in user_err else "unknown"
                    return "unknown"
            return "invalid" if "401" in user_err else "unknown"

    def accessible_accounts(self) -> Optional[List[str]]:
        """Account ids the token can list, or None if it lacks Account:Read."""
        try:
            body = _request(f"{CF_API}/accounts?per_page=50", self._token)
        except EmbeddingError:
            return None
        ids = [
            str(a["id"])
            for a in (body.get("result") or [])
            if isinstance(a, dict) and a.get("id")
        ]
        return ids


def get_embedder(cfg: Config) -> Optional[CloudflareEmbedder]:
    """An embedder when semantic search is configured, else None.

    Missing Workers AI tokens are filled from ``wrangler login`` when the CLI
    is available. ``CF_API_TOKEN`` in the environment hijacks Wrangler and is
    often an R2 dashboard token; those are replaced in-memory with OAuth.
    A 401 still retries Wrangler OAuth in ``CloudflareEmbedder.embed``.
    """
    provider = (cfg.embedding_provider or "none").strip().lower()
    if provider != "cloudflare":
        if cfg.is_embedding_configured():
            return CloudflareEmbedder(cfg)
        return None
    # The embed Worker uses its own Bearer; Wrangler OAuth is the wrong secret.
    if cfg.cf_ai_run_url:
        return CloudflareEmbedder(cfg) if cfg.cf_api_token else None
    env_keys = [k for k in ("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN") if os.environ.get(k)]
    need_wrangler = (
        not cfg.cf_api_token
        or not cfg.embedding_account_id
        or bool(env_keys)
    )
    filled = cfg
    if need_wrangler:
        try:
            from .wrangler_creds import discover, fill_config

            filled = fill_config(
                cfg,
                discover(probe=False),
                replace_token=bool(env_keys),
            )
        except Exception:  # noqa: BLE001
            filled = cfg
    if filled.cf_api_token and filled.embedding_account_id:
        return CloudflareEmbedder(filled)
    return None


def diagnose(cfg: Config) -> Dict[str, Any]:
    """Probe the configured provider. Returns ``{ok, message}`` for the UI/CLI."""
    provider = (cfg.embedding_provider or "none").strip().lower()
    if provider == "none":
        return {"ok": True, "message": "Embeddings are disabled (provider = none)."}
    env_keys = [k for k in ("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN") if os.environ.get(k)]
    emb = get_embedder(cfg)
    if emb is None:
        hint = (
            "Cloudflare API token is not set. Create one with Account → Workers AI → "
            "Read, or run `wrangler login` then `memory config from-wrangler`."
        )
        if env_keys:
            hint += (
                f" {', '.join(env_keys)} is set in the environment and overrides "
                "creds.db; Wrangler also prefers it over `wrangler login`. Unset it "
                "if it is an R2 dashboard token."
            )
        return {"ok": False, "message": hint}
    try:
        vec = emb.embed_one("memory embedding test")
    except Exception as exc:  # noqa: BLE001
        msg = f"✗ Embedding error: {exc}"
        text = str(exc)
        if env_keys:
            msg += (
                f"\nEnv: {', '.join(env_keys)} overrides saved credentials and "
                "Wrangler OAuth (deprecated CF_API_TOKEN). Unset it to use "
                "`wrangler login`, or run `memory config wrangler`."
            )
        if "401" in text or "403" in text:
            status = emb.token_status()
            if status == "invalid":
                msg += (
                    "\nToken check: the API token is invalid, expired, or revoked — "
                    "create a new one at https://dash.cloudflare.com/profile/api-tokens."
                )
            elif status == "oauth":
                msg += (
                    "\nToken is Wrangler OAuth (cfoat_). Cloudflare's token-verify "
                    "API rejects it even when Workers AI works. Unset CF_API_TOKEN "
                    "so `wrangler login` is used, or run `memory config wrangler`."
                )
            elif status == "valid":
                accounts = emb.accessible_accounts()
                if accounts is not None and cfg.embedding_account_id not in accounts:
                    msg += (
                        "\nToken check: the token is valid but can only see account(s) "
                        f"{', '.join(accounts) or '(none)'} — not {cfg.embedding_account_id}. "
                        "Set cf_account_id to the Workers AI account (it can differ from R2), "
                        "or add this account to the token's 'Account Resources'."
                    )
                else:
                    msg += (
                        "\nToken check: the token is valid, so it is missing the Workers AI "
                        "permission. Create a token with Permission = Account → Workers AI → "
                        "Read and this account "
                        f"({cfg.embedding_account_id}) under 'Account Resources': "
                        "https://dash.cloudflare.com/profile/api-tokens"
                    )
            else:
                msg += (
                    "\nCheck that the token has 'Workers AI: Read' for this account, that "
                    "the account ID is correct, and that you pasted an API Token — not an "
                    "R2 access key/secret or the Global API Key."
                )
        return {"ok": False, "message": msg}
    return {
        "ok": True,
        "message": (
            f"✓ {cfg.embedding_model} returned a {len(vec)}-dim vector "
            f"(configured dims: {cfg.embedding_dims})."
        ),
    }
