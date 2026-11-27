"""Interactive setup wizard: `memory setup`.

Two deployment shapes:
    hosted       — remote HTTP API + Bearer token; no local Mongo/R2
    self-hosted  — MongoDB + R2 credentials on this machine

Prompts, live-tests the connections (self-hosted also runs a
store/search/get/delete round trip), and saves the result: non-secret
settings to ~/.config/memory/config.toml and credentials to
~/.config/memory/creds.db (both mode 0600).

Modes:
    memory setup                 interactive (default)
    memory setup --check         non-interactive; just test current config
    memory setup --non-interactive  read env/flags, no prompts (CI)
    memory setup --force         overwrite an existing config file
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import replace
from typing import Optional, Tuple
from uuid import uuid4

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt

from . import mcp_install
from .config import Config, config_path, creds_path, mask_secrets
from .r2 import R2Client, R2Error

console = Console()

MODES = ("hosted", "self-hosted")


def _configured_mode(cfg: Config) -> str:
    """Hosted when a remote token is set and local backends are not."""
    if cfg.memory_api_token and not cfg.is_complete():
        return "hosted"
    return "self-hosted"


def run_setup(
    *,
    check_only: bool = False,
    non_interactive: bool = False,
    force: bool = False,
    mcp: bool = True,
    cfg: Optional[Config] = None,
) -> int:
    """Run the wizard. Returns a process exit code (0 ok, 1 failure)."""
    console.print(
        Panel.fit(
            "[bold]memory[/bold] — global memory setup\n"
            "hosted: remote HTTP API + token  ·  self-hosted: MongoDB Atlas + R2",
            border_style="cyan",
        )
    )

    # Load whatever we already have (partial allowed), so prompts have defaults.
    base = cfg or Config.load(allow_partial=True)

    if check_only:
        if _configured_mode(base) == "hosted":
            ok = _check_hosted(base, console)
            console.print()
            console.print(
                "[bold green]All checks passed.[/bold green]"
                if ok
                else "[bold red]One or more checks failed.[/bold red]"
            )
            return 0 if ok else 1
        return _run_checks(base, console)

    if non_interactive:
        if _configured_mode(base) == "hosted":
            if not base.memory_api_token:
                console.print(
                    "[red]Non-interactive hosted setup needs MEMORY_API_TOKEN.[/red]"
                )
                return 1
            return _save_and_check_hosted(base, force, console, mcp=mcp)
        if not base.is_complete():
            console.print(
                "[red]Non-interactive mode but config is incomplete. Missing: "
                + ", ".join(base.missing())
                + "[/red]"
            )
            return 1
        return _save_and_check(base, force, console, mcp=mcp)

    # Interactive: pick a deployment shape, prompt each section, test before saving.
    if _choose_mode(base) == "hosted":
        hosted = _prompt_hosted(base, console)
        return _save_and_check_hosted(hosted, force, console, mcp=mcp)

    cfg = _prompt_mongo(base, console)
    cfg = _prompt_wrangler(cfg, console)
    cfg = _prompt_r2(cfg, console)
    return _save_and_check(cfg, force, console, mcp=mcp)


def _choose_mode(base: Config) -> str:
    """Ask where the memory lives; default to whatever is already configured."""
    console.print("\n[bold cyan]0) Where does memory live?[/bold cyan]")
    console.print("  hosted       — remote HTTP API + token (no local Mongo/R2)")
    console.print("  self-hosted  — MongoDB + R2 credentials on this machine")
    return Prompt.ask("Setup mode", choices=list(MODES), default=_configured_mode(base))


# ── Section prompts ─────────────────────────────────────────────────────
def _prompt_mongo(base: Config, c: Console) -> Config:
    c.print("\n[bold cyan]1) MongoDB Atlas[/bold cyan] (search index)")
    c.print("Get your connection string from Atlas → Connect → Drivers.")
    uri = _prompt_default("MONGODB_URI", base.mongodb_uri, secret=True, c=c)
    db = _prompt_default("MONGODB_DB", base.mongodb_db or "llm_memory", c=c)
    coll = _prompt_default(
        "MEMORY_COLLECTION", base.memory_collection or "memories", c=c
    )
    return replace(base, mongodb_uri=uri, mongodb_db=db, memory_collection=coll)


def _prompt_wrangler(base: Config, c: Console) -> Config:
    """Offer to fill Workers AI from `wrangler login` when the CLI is present."""
    try:
        from .wrangler_creds import apply_to_config, discover

        disc = discover()
    except Exception:  # noqa: BLE001
        return base
    if not disc.logged_in:
        return base
    c.print("\n[bold cyan]Wrangler[/bold cyan] (Cloudflare login)")
    c.print(f"Logged in as {disc.email or disc.auth_type or 'wrangler'}.")
    if disc.env_overrides:
        c.print(
            "[yellow]Ignoring "
            + ", ".join(disc.env_overrides)
            + " so discovery uses `wrangler login`, not an R2 dashboard token.[/yellow]"
        )
    for a in disc.accounts:
        extra = []
        extra.append(f"AI={a.ai_status}" + (f" {a.ai_dims}d" if a.ai_dims else ""))
        extra.append(f"R2={a.r2_status}")
        c.print(f"  {a.name or a.id}: {', '.join(extra)}")
    if not disc.account_with_ai():
        c.print("[dim]Workers AI not usable on this Wrangler account; skip.[/dim]")
        return base
    if not Confirm.ask("Use Wrangler for Workers AI embeddings?", default=True):
        return base
    return apply_to_config(base, disc, save_token=False)


def _prompt_r2(base: Config, c: Console) -> Config:
    c.print("\n[bold cyan]2) Cloudflare R2[/bold cyan] (content store)")
    c.print("Find these in Cloudflare dashboard → R2 → Manage R2 API tokens.")
    account = _prompt_default("R2_ACCOUNT_ID", base.r2_account_id, c=c)
    access_key = _prompt_default(
        "R2_ACCESS_KEY_ID", base.r2_access_key_id, secret=True, c=c
    )
    secret_key = _prompt_default(
        "R2_SECRET_ACCESS_KEY", base.r2_secret_access_key, secret=True, c=c
    )
    bucket = _prompt_default("R2_BUCKET", base.r2_bucket or "llm-memory", c=c)
    endpoint = Prompt.ask(
        "R2_ENDPOINT",
        default=base.r2_endpoint
        or (f"https://{account}.r2.cloudflarestorage.com" if account else ""),
    )
    public_base = Prompt.ask(
        "R2_PUBLIC_BASE (optional — leave blank for private bucket)",
        default=base.r2_public_base or "",
    )
    presign_str = Prompt.ask(
        "R2_PRESIGN_TTL (seconds)", default=str(base.r2_presign_ttl or 3600)
    )
    try:
        presign = int(presign_str)
    except ValueError:
        presign = 3600
    return replace(
        base,
        r2_account_id=account,
        r2_access_key_id=access_key,
        r2_secret_access_key=secret_key,
        r2_bucket=bucket,
        r2_endpoint=endpoint,
        r2_public_base=public_base,
        r2_presign_ttl=presign,
    )


def _prompt_hosted(base: Config, c: Console) -> Config:
    c.print("\n[bold cyan]Hosted memory[/bold cyan] (remote HTTP API)")
    c.print("Create a Bearer token in the hosted UI → Tokens tab.")
    c.print("No local MongoDB or R2 credentials are needed.")
    api_base = _prompt_default(
        "MEMORY_API_BASE",
        base.memory_api_base or "https://llmcontext.duckdns.org",
        c=c,
    )
    token = _prompt_default("MEMORY_API_TOKEN", base.memory_api_token, secret=True, c=c)
    return replace(base, memory_api_base=api_base.rstrip("/"), memory_api_token=token)


# ── Connection checks ───────────────────────────────────────────────────
def _http_get_json(
    url: str, token: str, *, timeout: float = 15.0
) -> Tuple[int, Optional[object]]:
    """GET with a Bearer token. Returns (status, parsed-json); 0 = transport error."""
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace") or "{}"
            return int(resp.status), json.loads(body)
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    except Exception as exc:  # noqa: BLE001 — network/DNS/TLS all mean "unreachable"
        return 0, str(exc)


def _check_hosted(cfg: Config, c: Console) -> bool:
    base = (cfg.memory_api_base or "").rstrip("/")
    if not base:
        c.print("[red]✗ MEMORY_API_BASE not set[/red]")
        return False
    if not cfg.memory_api_token:
        c.print("[red]✗ MEMORY_API_TOKEN not set[/red]")
        return False
    c.print(f"[cyan]Testing hosted API at {base}…[/cyan]")
    status, payload = _http_get_json(f"{base}/api/memories?limit=1", cfg.memory_api_token)
    if status == 200:
        c.print("[green]✓ Hosted API reachable and token accepted[/green]")
        return True
    if status in (401, 403):
        c.print("[red]✗ Token rejected — create a new token in the hosted UI.[/red]")
    elif status == 0:
        c.print(f"[red]✗ Could not reach hosted API: {payload}[/red]")
    else:
        c.print(f"[red]✗ Hosted API returned HTTP {status}[/red]")
    return False


def _run_checks(cfg: Config, c: Console) -> int:
    ok = True
    ok &= _check_mongo(cfg, c)
    ok &= _check_r2(cfg, c)
    if ok:
        ok &= _check_roundtrip(cfg, c)
    c.print()
    c.print(
        "[bold green]All checks passed.[/bold green]"
        if ok
        else "[bold red]One or more checks failed.[/bold red]"
    )
    return 0 if ok else 1


def _check_roundtrip(cfg: Config, c: Console) -> bool:
    """Store → search → get → delete a throwaway memory.

    Proves both backends handle real reads and writes, not just connects.
    """
    from .store import MemoryStore

    title = f"setup-check-{uuid4().hex[:8]}"
    probe = f"roundtrip{uuid4().hex[:10]}"
    c.print("[cyan]Round trip: store → search → get → delete…[/cyan]")
    store: Optional[MemoryStore] = None
    mid: Optional[str] = None
    try:
        store = MemoryStore(cfg)
        doc = store.store(title=title, content=probe, tags=["setup-check"])
        mid = doc["id"]
        hits = store.search(probe, limit=5, mode="keyword")
        if not any(h.get("id") == mid for h in hits):
            raise RuntimeError("stored memory was not returned by search")
        got = store.get(mid)
        if got.get("title") != title:
            raise RuntimeError("fetched memory title does not match")
        c.print("[green]✓ Round trip succeeded[/green]")
        return True
    except Exception as exc:  # noqa: BLE001 — any backend failure blocks saving
        c.print(f"[red]✗ Round trip failed: {exc}[/red]")
        return False
    finally:
        if store is not None and mid:
            try:
                store.delete(mid)
            except Exception:  # noqa: BLE001 — probe cleanup is best effort
                c.print(
                    f"[yellow]! Could not delete probe memory {mid}; remove it manually.[/yellow]"
                )


def _check_mongo(cfg: Config, c: Console) -> bool:
    if not cfg.is_mongo_configured():
        c.print("[red]✗ MongoDB: MONGODB_URI not set[/red]")
        return False
    c.print("[cyan]Testing MongoDB connection…[/cyan]")
    from .store import diagnose_mongo

    d = diagnose_mongo(cfg)
    c.print(d.message())
    if not d.ok and d.hint:
        for line in d.hint.splitlines():
            c.print(f"[dim]    {line}[/dim]")
    return d.ok


def _check_r2(cfg: Config, c: Console) -> bool:
    if not cfg.is_r2_configured():
        c.print("[red]✗ R2: account/access/secret not all set[/red]")
        return False
    c.print("[cyan]Testing R2 connection…[/cyan]")
    try:
        r2 = R2Client(cfg)
        d = r2.diagnose()
        if d.ok:
            c.print(f"[green]{d.message()}[/green]")
            return True
        if d.status == "missing_bucket":
            c.print(f"[yellow]! Bucket '{cfg.r2_bucket}' does not exist.[/yellow]")
            if Confirm.ask("Create it now?", default=True):
                r2.create_bucket()
                c.print(f"[green]✓ Created bucket '{cfg.r2_bucket}'[/green]")
                return True
            c.print(
                "[yellow]Skipping R2 — store operations will fail until the bucket exists.[/yellow]"
            )
            return False
        # auth / network / error
        c.print(f"[red]{d.message()}[/red]")
        return False
    except R2Error as exc:
        c.print(f"[red]✗ R2 error: {exc}[/red]")
        return False
    except Exception as exc:  # noqa: BLE001
        c.print(f"[red]✗ R2 error: {exc}[/red]")
        return False


def _save_and_check(cfg: Config, force: bool, c: Console, mcp: bool = True) -> int:
    # Connection tests before persisting. _run_checks returns 0 on success.
    if _run_checks(cfg, c) != 0:
        c.print(
            "\n[yellow]Config not saved — fix the issues above and re-run.[/yellow]"
        )
        return 1
    return _persist(cfg, force, c, mcp=mcp, hosted=False)


def _save_and_check_hosted(
    cfg: Config, force: bool, c: Console, mcp: bool = True
) -> int:
    if not _check_hosted(cfg, c):
        c.print(
            "\n[yellow]Config not saved — fix the issues above and re-run.[/yellow]"
        )
        return 1
    return _persist(cfg, force, c, mcp=mcp, hosted=True)


def _persist(cfg: Config, force: bool, c: Console, *, mcp: bool, hosted: bool) -> int:
    path = config_path()
    if path.exists() and not force:
        if not Confirm.ask(f"\nOverwrite existing config at {path}?", default=False):
            c.print("[yellow]Keeping existing config.[/yellow]")
            return 0

    written = cfg.save(path)
    c.print(
        f"\n[green]✓ Saved settings to {written} (chmod 0600)[/green]"
    )
    c.print(f"[green]✓ Saved credentials to {creds_path()} (SQLite, chmod 0600)[/green]")

    # Optionally register the MCP server with detected LLM tools.
    if mcp:
        try:
            installed = mcp_install.install_all()
            if installed:
                c.print(
                    f"[green]✓ Registered memory MCP for:[/green] {', '.join(installed)}"
                )
            else:
                c.print(
                    "[dim]No new MCP registrations (tools already have it, or none detected).[/dim]"
                )
        except Exception:  # noqa: BLE001 — MCP registration must not fail setup
            c.print("[dim]MCP registration skipped (see `memory mcp status`).[/dim]")

    if hosted:
        base = cfg.memory_api_base.rstrip("/")
        c.print("\nNext steps:")
        c.print(f"  • Remote MCP URL: [bold]{base}/api/mcp/[/bold]")
        c.print(
            f'  • Try it: [bold]curl -H "Authorization: Bearer $MEMORY_API_TOKEN" '
            f"{base}/api/memories?limit=1[/bold]"
        )
        c.print("  • Point any HTTP client at the API — no local databases involved")
        c.print("  • Review with [bold]memory config show[/bold] (secrets masked)")
        return 0

    c.print("\nNext steps:")
    c.print("  • [bold]memory store --title ... --content ...[/bold]")
    c.print('  • [bold]memory search "query"[/bold]')
    c.print("  • Register the MCP server — see references/mcp-registration.md")
    c.print("  • Review with [bold]memory config show[/bold] (secrets masked)")
    return 0


# ── Prompt helpers ──────────────────────────────────────────────────────
def _prompt_default(
    name: str, default: str, *, secret: bool = False, c: Console
) -> str:
    """Prompt with a (masked) default; empty input keeps the default."""
    shown = default if (default and not secret) else ("<set>" if default else "")
    prompt = f"{name}" + (f" [{shown}]" if shown else "")
    val = Prompt.ask(prompt, password=secret, default="" if secret else (default or ""))
    if secret:
        # Empty input → keep existing default (don't blank it out).
        return val if val else default
    return val


def show_config(cfg: Config, c: Optional[Console] = None) -> None:
    """Print the resolved config with secrets masked."""
    c = c or console
    data = mask_secrets(cfg.as_dict())
    # Show the resolved endpoint too.
    data["r2_resolved_endpoint"] = (
        cfg.r2_resolved_endpoint or "(derived from account id)"
    )
    c.print(
        Panel.fit(
            "\n".join(f"[bold]{k}[/bold]: {v}" for k, v in data.items()),
            title=f"config — {config_path()} (creds: {creds_path()})",
            border_style="cyan",
        )
    )
