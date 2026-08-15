"""Pure, dependency-free helpers for the web UI.

These mirror the unit-testable helpers in ``setup_gui`` but live here so the
web UI does not import tkinter (``setup_gui`` imports tkinter at module level,
which would force every web-UI user to have a working Tk installation). The
implementations are identical; if they diverge, the tkinter GUI is the source
of truth — these track it.

Kept separate from ``app.py`` so they can be unit-tested headlessly without
constructing a FastAPI app.
"""

from __future__ import annotations

from ..config import DEFAULTS


def derive_endpoint(account_id: str, endpoint: str) -> str:
    """Resolved R2 endpoint: explicit endpoint, else derived from account id."""
    if endpoint and endpoint.strip():
        return endpoint.strip().rstrip("/")
    if account_id and account_id.strip():
        return f"https://{account_id.strip()}.r2.cloudflarestorage.com"
    return ""


def clamp_limit(value, *, minimum: int = 5, maximum: int = 200) -> int:
    try:
        return max(minimum, min(int(value), maximum))
    except (TypeError, ValueError):
        return (minimum + maximum) // 2


def coerce_ttl(raw) -> int:
    """Parse a TTL field; empty/invalid falls back to the config default."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULTS["r2_presign_ttl"]


def validate_ttl(raw: str) -> bool:
    """Validation callback for the TTL entry; empty means 'use default'."""
    if not raw.strip():
        return True
    try:
        return int(raw) >= 0
    except ValueError:
        return False


def completeness_text(cfg) -> str:
    """Short backend-status line, e.g. 'MongoDB ✓   R2 ✗ (access key id)'."""
    parts = ["MongoDB ✓" if cfg.is_mongo_configured() else "MongoDB ✗ (uri)"]
    if cfg.is_r2_configured():
        parts.append("R2 ✓")
    else:
        missing = [
            name
            for name, ok in (
                ("account id", bool(cfg.r2_account_id)),
                ("access key id", bool(cfg.r2_access_key_id)),
                ("secret access key", bool(cfg.r2_secret_access_key)),
            )
            if not ok
        ]
        parts.append(f"R2 ✗ ({', '.join(missing)})")
    return "   ".join(parts)
