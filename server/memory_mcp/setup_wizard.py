"""Interactive setup wizard: `memory setup`.

Prompts for MongoDB + R2 credentials, live-tests both connections, and
saves the result: non-secret settings to ~/.config/memory/config.toml and
backend credentials to ~/.config/memory/creds.db (both mode 0600).

Modes:
    memory setup                 interactive (default)
    memory setup --check         non-interactive; just test current config
    memory setup --non-interactive  read env/flags, no prompts (CI)
    memory setup --force         overwrite an existing config file
"""

from __future__ import annotations

from dataclasses import replace
from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt

from . import mcp_install
from .config import Config, config_path, creds_path, mask_secrets
from .r2 import R2Client, R2Error

console = Console()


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
            "MongoDB Atlas (search index) + Cloudflare R2 (content store)",
            border_style="cyan",
        )
    )

    # Load whatever we already have (partial allowed), so prompts have defaults.
    base = cfg or Config.load(allow_partial=True)

    if check_only:
        return _run_checks(base, console)

    if non_interactive:
        if not base.is_complete():
            console.print(
                "[red]Non-interactive mode but config is incomplete. Missing: "
                + ", ".join(base.missing())
                + "[/red]"
            )
            return 1
        return _save_and_check(base, force, console, mcp=mcp)

    # Interactive: prompt each section, then test before saving.
    cfg = _prompt_mongo(base, console)
    cfg = _prompt_wrangler(cfg, console)
    cfg = _prompt_r2(cfg, console)
    return _save_and_check(cfg, force, console, mcp=mcp)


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


# ── Connection checks ───────────────────────────────────────────────────
def _run_checks(cfg: Config, c: Console) -> int:
    ok = True
    ok &= _check_mongo(cfg, c)
    ok &= _check_r2(cfg, c)
    c.print()
    c.print(
        "[bold green]All checks passed.[/bold green]"
        if ok
        else "[bold red]One or more checks failed.[/bold red]"
    )
    return 0 if ok else 1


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
