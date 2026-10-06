"""Embeddings for semantic search — Cloudflare Workers AI (``@cf/baai/bge-*``).

Provider "none" (config) disables this entirely; the store then behaves exactly
as before. Vectors are stored in the existing ``embedding`` index field and
ranked in-app by cosine (no Atlas M10+ / Vectorize needed at this scale).
"""

from __future__ import annotations

import json
import urllib.request
from typing import List, Optional, Sequence

from .config import Config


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


class CloudflareEmbedder:
    """Embeddings via Cloudflare Workers AI."""

    def __init__(self, cfg: Config):
        self._account = cfg.r2_account_id
        self._token = cfg.cf_api_token
        self._model = cfg.embedding_model
        self._dims = int(cfg.embedding_dims or 768)

    def embed(self, texts: List[str]) -> List[List[float]]:
        url = (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{self._account}/ai/run/{self._model}"
        )
        body = json.dumps({"text": list(texts)}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        vecs = (data.get("result") or {}).get("data") or []
        out = [[float(x) for x in v] for v in vecs]
        if out and len(out[0]) != self._dims:
            raise ValueError(
                f"embedding dims {len(out[0])} != configured {self._dims}"
            )
        return out

    def embed_one(self, text: str) -> List[float]:
        return self.embed([text])[0]


def get_embedder(cfg: Config) -> Optional[CloudflareEmbedder]:
    """An embedder when semantic search is configured, else None."""
    if cfg.is_embedding_configured():
        return CloudflareEmbedder(cfg)
    return None
