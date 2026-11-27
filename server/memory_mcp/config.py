"""Configuration resolution for the memory skill.

Resolution order (highest precedence first):
    1. environment variables           (e.g. MONGODB_URI)
    2. ~/.config/memory/creds.db       (SQLite credential store, written by
       `memory setup` — holds the backend secrets)
    3. ~/.config/memory/config.toml    (non-secret settings + legacy creds)
    4. built-in defaults

Env vars ALWAYS override both files, so the same install can be used in CI
(env vars) and interactively (SQLite + TOML).

Backend credentials (Mongo URI, R2 account id + access key id + secret) are
stored in a SQLite database (``creds.db``), while non-secret settings live in
``config.toml``. Both files are created with mode 0600 and the directory 0700;
secrets should never be world-readable. ``mask_secrets()`` returns a redacted
view safe to print.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

try:  # Python 3.11+
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover - 3.9/3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

import tomli_w

# ── Constants ────────────────────────────────────────────────────────────
# Resolved lazily so tests (and `MEMORY_CONFIG_DIR`) can redirect the location
# at runtime — a module-level constant would be frozen at import time.
DEFAULT_CONFIG_DIR = Path.home() / ".config" / "memory"
DEFAULT_CONFIG_FILE_NAME = "config.toml"
DEFAULT_CREDS_FILE_NAME = "creds.db"


def config_dir() -> Path:
    """Resolve the config directory, honouring MEMORY_CONFIG_DIR at call time."""
    override = os.environ.get("MEMORY_CONFIG_DIR")
    return Path(override) if override else DEFAULT_CONFIG_DIR


def config_path() -> Path:
    """Resolve the config file path (lazy)."""
    return config_dir() / DEFAULT_CONFIG_FILE_NAME


def creds_path() -> Path:
    """Resolve the SQLite credential-store path (lazy)."""
    return config_dir() / DEFAULT_CREDS_FILE_NAME


# Keys considered secret — masked in `config show`.
SECRET_KEYS = {
    "mongodb_uri",
    "r2_access_key_id",
    "r2_secret_access_key",
    "cf_api_token",
    "telegram_gateway_token",
    "memory_api_token",
    "metrics_token",
}

# Backend credentials persisted in the SQLite store instead of config.toml.
CREDENTIAL_KEYS = frozenset(
    {
        "mongodb_uri",
        "r2_account_id",
        "r2_access_key_id",
        "r2_secret_access_key",
        "cf_api_token",
        "telegram_gateway_token",
        "memory_api_token",
        "metrics_token",
    }
)

# URIs used by unit tests. Config.save() refuses to persist these into the
# live ~/.config/memory directory (pytest fixtures used to clobber production).
_TEST_MONGO_URIS = frozenset(
    {
        "mongodb://test",
        "mongodb://test/example",
    }
)

# Default values used when neither env nor config provides a value.
DEFAULTS: Dict[str, Any] = {
    "mongodb_db": "llm_memory",
    "memory_collection": "memories",
    "r2_bucket": "llm-memory",
    "r2_presign_ttl": 3600,
    "default_scope": "global",
    "embedding_provider": "none",
    "embedding_model": "@cf/baai/bge-base-en-v1.5",
    "embedding_dims": 768,
    "telegram_gateway_url": "https://tg.dev4help.in",
    "memory_api_base": "https://llmcontext.duckdns.org",
    "rate_limit_per_min": 0,
}

# Mapping of UPPER_SNAKE env var → lower_snake config key.
ENV_MAP: Dict[str, str] = {
    "MONGODB_URI": "mongodb_uri",
    "MONGODB_DB": "mongodb_db",
    "MEMORY_COLLECTION": "memory_collection",
    "R2_ACCOUNT_ID": "r2_account_id",
    "R2_ACCESS_KEY_ID": "r2_access_key_id",
    "R2_SECRET_ACCESS_KEY": "r2_secret_access_key",
    "R2_BUCKET": "r2_bucket",
    "R2_ENDPOINT": "r2_endpoint",
    "R2_PUBLIC_BASE": "r2_public_base",
    "R2_PRESIGN_TTL": "r2_presign_ttl",
    "MEMORY_DEFAULT_SCOPE": "default_scope",
    "MEMORY_EMBEDDING_PROVIDER": "embedding_provider",
    "MEMORY_EMBEDDING_MODEL": "embedding_model",
    "MEMORY_EMBEDDING_DIMS": "embedding_dims",
    "CF_ACCOUNT_ID": "cf_account_id",
    "CF_API_TOKEN": "cf_api_token",
    "CF_AI_RUN_URL": "cf_ai_run_url",
    "TELEGRAM_GATEWAY_URL": "telegram_gateway_url",
    "TELEGRAM_GATEWAY_API_TOKEN": "telegram_gateway_token",
    "TELEGRAM_ALLOW_CHAT_IDS": "telegram_allow_chat_ids",
    "MEMORY_API_BASE": "memory_api_base",
    "MEMORY_API_TOKEN": "memory_api_token",
    "MEMORY_RATE_LIMIT_PER_MIN": "rate_limit_per_min",
    "MEMORY_METRICS_TOKEN": "metrics_token",
}


class CredentialStore:
    """SQLite-backed store for backend credentials (secrets).

    A single ``credentials`` key/value table. The DB file lives at
    ``creds_path()`` (``~/.config/memory/creds.db`` by default) and is
    created with mode 0600 inside a 0700 directory.
    """

    def __init__(self, path: Optional[Path] = None):
        self._path = path or creds_path()

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._path.parent.chmod(0o700)
        except OSError:
            pass
        conn = sqlite3.connect(str(self._path))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS credentials ("
            " key TEXT PRIMARY KEY,"
            " value TEXT NOT NULL,"
            " updated_at TEXT NOT NULL"
            ")"
        )
        return conn

    def read_all(self) -> Dict[str, str]:
        """Return {key: value} for every stored credential ({} if no DB)."""
        if not self._path.exists():
            return {}
        try:
            with closing(self._connect()) as conn, conn:
                rows = conn.execute("SELECT key, value FROM credentials").fetchall()
            return {k: v for k, v in rows}
        except sqlite3.Error as exc:
            raise ConfigError(
                f"Could not read credential store {self._path}: {exc}"
            ) from exc

    def write(self, values: Dict[str, str]) -> None:
        """Upsert the given {key: value} pairs."""
        if not values:
            return
        now = datetime.now(timezone.utc).isoformat()
        try:
            with closing(self._connect()) as conn, conn:
                conn.executemany(
                    "INSERT INTO credentials (key, value, updated_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    " value = excluded.value, updated_at = excluded.updated_at",
                    [(k, v, now) for k, v in values.items()],
                )
        except sqlite3.Error as exc:
            raise ConfigError(
                f"Could not write credential store {self._path}: {exc}"
            ) from exc
        self._path.chmod(0o600)

    def remove(self, *keys: str) -> None:
        """Delete credentials by key (used to clear a previously-set secret)."""
        if not keys:
            return
        try:
            with closing(self._connect()) as conn, conn:
                conn.executemany(
                    "DELETE FROM credentials WHERE key = ?", [(k,) for k in keys]
                )
        except sqlite3.Error as exc:
            raise ConfigError(
                f"Could not update credential store {self._path}: {exc}"
            ) from exc


@dataclass
class Config:
    """Resolved configuration. Construct via `Config.load()`."""

    # MongoDB
    mongodb_uri: str = ""
    mongodb_db: str = DEFAULTS["mongodb_db"]
    memory_collection: str = DEFAULTS["memory_collection"]

    # Cloudflare R2
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = DEFAULTS["r2_bucket"]
    r2_endpoint: str = ""
    r2_public_base: str = ""
    r2_presign_ttl: int = DEFAULTS["r2_presign_ttl"]

    # Behaviour
    default_scope: str = DEFAULTS["default_scope"]

    # Semantic search (Phase 2) — optional; provider "none" disables it.
    embedding_provider: str = DEFAULTS["embedding_provider"]
    embedding_model: str = DEFAULTS["embedding_model"]
    embedding_dims: int = DEFAULTS["embedding_dims"]
    cf_account_id: str = ""
    cf_api_token: str = ""
    # Optional override for Workers AI run URL (dedicated embed Worker). Empty
    # uses https://api.cloudflare.com/client/v4/accounts/{id}/ai/run/{model}.
    cf_ai_run_url: str = ""

    # Phase 5 — Telegram capture, API workers, rate limit
    telegram_gateway_url: str = DEFAULTS["telegram_gateway_url"]
    telegram_gateway_token: str = ""
    telegram_allow_chat_ids: str = ""
    memory_api_base: str = DEFAULTS["memory_api_base"]
    memory_api_token: str = ""
    rate_limit_per_min: int = DEFAULTS["rate_limit_per_min"]
    metrics_token: str = ""

    # ── Derived helpers ──────────────────────────────────────────────
    @property
    def r2_resolved_endpoint(self) -> str:
        """Endpoint, derived from account id if not set explicitly."""
        if self.r2_endpoint:
            return self.r2_endpoint.rstrip("/")
        if self.r2_account_id:
            return f"https://{self.r2_account_id}.r2.cloudflarestorage.com"
        return ""

    def is_mongo_configured(self) -> bool:
        return bool(self.mongodb_uri)

    def is_r2_configured(self) -> bool:
        return all(
            [self.r2_account_id, self.r2_access_key_id, self.r2_secret_access_key]
        )

    @property
    def embedding_account_id(self) -> str:
        """Account used for Workers AI. Falls back to the R2 account when unset."""
        return (self.cf_account_id or self.r2_account_id or "").strip()

    def is_embedding_configured(self) -> bool:
        """Semantic search is usable (provider cloudflare + token + account)."""
        if (self.embedding_provider or "none").strip().lower() != "cloudflare":
            return False
        return bool(self.cf_api_token and self.embedding_account_id)

    def is_complete(self) -> bool:
        return self.is_mongo_configured() and self.is_r2_configured()

    def missing(self) -> list[str]:
        """Human-readable list of missing required fields."""
        miss = []
        if not self.mongodb_uri:
            miss.append("MONGODB_URI")
        if not self.r2_account_id:
            miss.append("R2_ACCOUNT_ID")
        if not self.r2_access_key_id:
            miss.append("R2_ACCESS_KEY_ID")
        if not self.r2_secret_access_key:
            miss.append("R2_SECRET_ACCESS_KEY")
        return miss

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)

    # ── Load / save ──────────────────────────────────────────────────
    @classmethod
    def load(cls, *, allow_partial: bool = False) -> Config:
        """Resolve config from env + file + defaults.

        Args:
            allow_partial: if False (default), raise `ConfigError` when required
                fields (Mongo URI, R2 creds) are missing — the right behaviour
                for the server/CLI runtime. Set True in the setup wizard.
        """
        cfg = cls()

        # 1. config.toml (lowest precedence after defaults) — non-secret
        #    settings, plus any credentials left over from pre-SQLite installs.
        file_values = _read_file()
        for k, v in file_values.items():
            if hasattr(cfg, k) and v is not None and v != "":
                setattr(cfg, k, _coerce(k, v))

        # 2. SQLite credential store (overrides file credentials).
        cred_values = CredentialStore().read_all()
        for k, v in cred_values.items():
            if k in CREDENTIAL_KEYS and hasattr(cfg, k) and v is not None and v != "":
                setattr(cfg, k, _coerce(k, v))

        # 3. env (overrides everything)
        for env_key, cfg_key in ENV_MAP.items():
            val = os.environ.get(env_key)
            if val is not None and val != "":
                setattr(cfg, cfg_key, _coerce(cfg_key, val))

        if not allow_partial and not cfg.is_complete():
            missing = ", ".join(cfg.missing())
            raise ConfigError(
                f"Memory skill is not configured. Missing: {missing}.\n"
                f"Run `memory setup` to configure, or set these env vars / "
                f"edit {config_path()} / {creds_path()}."
            )
        return cfg

    def save(self, path: Optional[Path] = None, *, credentials: bool = True) -> Path:
        """Write config to disk with secure permissions (0600). Returns the
        TOML path; credentials are written to the SQLite store alongside it.

        ``credentials=False`` updates TOML settings only (used by Wrangler
        import so a leftover pytest Mongo URI cannot clobber live creds).
        """
        path = path or config_path()
        uri = (self.mongodb_uri or "").strip().rstrip("/")
        isolated = bool(os.environ.get("MEMORY_CONFIG_DIR"))
        if credentials and not isolated and uri in _TEST_MONGO_URIS:
            raise ConfigError(
                "Refusing to write a test Mongo URI to the live config directory "
                f"({path}). Set MEMORY_CONFIG_DIR to a temp dir first."
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        # Restrict directory.
        try:
            path.parent.chmod(0o700)
        except OSError:
            pass

        # Split: credentials → SQLite, everything else → TOML. Drop empty
        # strings to keep the TOML clean and to clear emptied credentials.
        data = {k: v for k, v in self.as_dict().items() if v != "" and v is not None}
        cred_values = {k: data[k] for k in CREDENTIAL_KEYS if k in data}
        toml_data = {k: v for k, v in data.items() if k not in CREDENTIAL_KEYS}

        if credentials:
            store = CredentialStore()
            store.write(cred_values)
            cleared = [k for k in CREDENTIAL_KEYS if k not in data]
            if cleared:
                store.remove(*cleared)

        # tomli_w only writes dicts.
        with open(path, "wb") as f:
            tomli_w.dump(toml_data, f)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return path


# ── Helpers ──────────────────────────────────────────────────────────────
def _read_file() -> Dict[str, Any]:
    path = config_path()
    if not path.exists():
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc


def _coerce(key: str, value: Any) -> Any:
    """Coerce string env/file values to the right Python type."""
    if key in {"r2_presign_ttl", "embedding_dims", "rate_limit_per_min"}:
        try:
            return int(value)
        except (TypeError, ValueError):
            return DEFAULTS.get(key, 0)
    return value


def mask_secrets(data: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy with secret values masked, safe to print."""
    masked: Dict[str, Any] = {}
    for k, v in data.items():
        if k in SECRET_KEYS and isinstance(v, str) and v:
            masked[k] = _mask(v)
        else:
            masked[k] = v
    return masked


def _mask(value: str) -> str:
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:3]}…{value[-3:]} ({len(value)} chars)"


class ConfigError(Exception):
    """Raised when configuration is missing or unreadable."""
