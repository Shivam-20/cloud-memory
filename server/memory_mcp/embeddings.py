"""Embeddings for semantic search — Cloudflare Workers AI (``@cf/baai/bge-*``).

Provider "none" (config) disables this entirely; the store then behaves exactly
as before. Vectors are stored in the existing ``embedding`` index field and
ranked in-app by cosine (no Atlas M10+ / Vectorize needed at this scale).
"""

from __future__ import annotations

import json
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
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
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

    def embed(self, texts: List[str]) -> List[List[float]]:
        url = f"{CF_API}/accounts/{self._account}/ai/run/{self._model}"
        body = _request(url, self._token, payload={"text": list(texts)})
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

    def embed_one(self, text: str) -> List[float]:
        return self.embed([text])[0]

    def token_status(self) -> str:
        """'valid' | 'invalid' | 'unknown' — via Cloudflare's token verify API."""
        try:
            _request(f"{CF_API}/user/tokens/verify", self._token)
            return "valid"
        except EmbeddingError as exc:
            return "invalid" if "401" in str(exc) else "unknown"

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
    """An embedder when semantic search is configured, else None."""
    if cfg.is_embedding_configured():
        return CloudflareEmbedder(cfg)
    return None


def diagnose(cfg: Config) -> Dict[str, Any]:
    """Probe the configured provider. Returns ``{ok, message}`` for the UI/CLI."""
    provider = (cfg.embedding_provider or "none").strip().lower()
    if provider == "none":
        return {"ok": True, "message": "Embeddings are disabled (provider = none)."}
    if not cfg.cf_api_token:
        return {"ok": False, "message": "Cloudflare API token is not set."}
    if not cfg.embedding_account_id:
        return {
            "ok": False,
            "message": "Cloudflare account ID is not set — set cf_account_id (Workers AI) or R2 account ID.",
        }
    emb = CloudflareEmbedder(cfg)
    try:
        vec = emb.embed_one("memory embedding test")
    except Exception as exc:  # noqa: BLE001
        msg = f"✗ Embedding error: {exc}"
        text = str(exc)
        if "401" in text or "403" in text:
            status = emb.token_status()
            if status == "invalid":
                msg += (
                    "\nToken check: the API token is invalid, expired, or revoked — "
                    "create a new one at https://dash.cloudflare.com/profile/api-tokens."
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
