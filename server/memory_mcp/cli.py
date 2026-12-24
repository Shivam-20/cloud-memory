"""Typer CLI for the memory skill.

Mirrors the MCP tools so a human (or shell script) can use the same
operations without an MCP client. Also provides `setup` (interactive
credential wizard) and `config show/path`.

Examples:
    memory setup
    memory store --title "Use JWT" --type decision --tag auth --tag backend \\
        --content "Decided on JWT (RS256)..."
    memory search "authentication"
    memory search "auth strategy" --mode semantic
    memory get abc123
    memory download abc123 --url
    memory delete abc123
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console
from rich.table import Table

from .config import Config, ConfigError, config_path
from . import mcp_install, mongo_db, organization_migration, sqlite_migration
from .setup_wizard import run_setup, show_config
from .store import MemoryStore, NotFound, StoreError
from .organization_service import OrganizationService, OrganizationServiceError

app = typer.Typer(
    name="memory",
    help="Global, searchable memory for all LLMs (MongoDB Atlas + Cloudflare R2). Organization management requires MEMORY_ORG_API=1; local CLI operations use trusted local configuration.",
    no_args_is_help=True,
    add_completion=False,
)
config_app = typer.Typer(help="Inspect resolved configuration.")
app.add_typer(config_app, name="config")
mcp_app = typer.Typer(help="Register the memory MCP server with installed LLM tools.")
app.add_typer(mcp_app, name="mcp")

console = Console()


# ── mcp install / uninstall / status ────────────────────────────────────
@mcp_app.command("install")
def mcp_install_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would happen, write nothing."),
) -> None:
    """Register the memory MCP server with every detected LLM tool."""
    installed = mcp_install.install_all(dry_run=dry_run)
    if dry_run:
        console.print("[yellow]Dry run — nothing written.[/yellow]")
    if installed:
        console.print(f"[green]Installed for:[/green] {', '.join(installed)}")
    else:
        console.print("[dim]No new registrations (tools already have it, or none detected).[/dim]")


@mcp_app.command("uninstall")
def mcp_uninstall_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would happen, write nothing."),
) -> None:
    """Remove the memory MCP server from every detected LLM tool."""
    removed = mcp_install.uninstall_all(dry_run=dry_run)
    if dry_run:
        console.print("[yellow]Dry run — nothing written.[/yellow]")
    if removed:
        console.print(f"[green]Removed from:[/green] {', '.join(removed)}")
    else:
        console.print("[dim]No registrations found.[/dim]")


@mcp_app.command("status")
def mcp_status_cmd() -> None:
    """Show which detected tools have the memory MCP server registered."""
    rows = mcp_install.status_all()
    table = Table(title="memory MCP registration")
    table.add_column("Tool", style="cyan")
    table.add_column("Detected", justify="center")
    table.add_column("Registered", justify="center")
    table.add_column("Config")
    for r in rows:
        table.add_row(
            r["label"],
            "✓" if r["detected"] else "–",
            "✓" if r["registered"] else "·",
            r["config"],
        )
    console.print(table)
    console.print("[dim]Run `memory mcp install` to register.[/dim]")


@mcp_app.command("list-tools")
def mcp_list_tools() -> None:
    """List all known LLM tools and their config paths."""
    table = Table(title="Known MCP tools")
    table.add_column("id")
    table.add_column("label")
    table.add_column("config")
    for t in mcp_install.build_tools():
        table.add_row(t["id"], t["label"], t["config_hint"])
    console.print(table)


# ── setup ───────────────────────────────────────────────────────────────
@app.command()
def setup(
    check: bool = typer.Option(
        False, "--check", help="Only test current config; no prompts."
    ),
    non_interactive: bool = typer.Option(
        False, "--non-interactive", help="Read env/flags only; for CI."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite existing config."),
    gui: bool = typer.Option(
        False,
        "--gui",
        help="Open the tkinter desktop GUI for entering/testing credentials.",
    ),
    web: bool = typer.Option(
        False,
        "--web",
        help="Open the modern web UI (localhost) in your default browser.",
    ),
    mcp: bool = typer.Option(
        True,
        "--mcp/--no-mcp",
        help="Register the memory MCP server with detected LLM tools after saving.",
    ),
) -> None:
    """Interactive credential wizard. Tests both connections, then saves."""
    if web:
        from .web.run import launch

        raise typer.Exit(code=launch())
    if gui:
        from .setup_gui import main as gui_main

        raise typer.Exit(code=gui_main())
    raise typer.Exit(
        code=run_setup(
            check_only=check, non_interactive=non_interactive, force=force, mcp=mcp
        )
    )


@app.command()
def ui(
    port: int = typer.Option(0, "--port", help="Port (0 = auto-pick a free one)."),
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Bind address (use 0.0.0.0 to expose on a network)."
    ),
    no_browser: bool = typer.Option(
        False, "--no-browser", help="Do not auto-open the browser."
    ),
) -> None:
    """Launch the modern web UI (same as `memory setup --web`)."""
    from .web.run import launch

    raise typer.Exit(code=launch(host=host, port=port, open_browser=not no_browser))


@config_app.command("show")
def config_show() -> None:
    """Show resolved config (secrets masked)."""
    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    show_config(cfg, console)


@config_app.command("path")
def config_path_cmd() -> None:
    """Print the config file path."""
    console.print(str(config_path()))


@config_app.command("wrangler")
def config_wrangler() -> None:
    """Discover Cloudflare accounts/tokens from `wrangler login` (no secrets)."""
    from .wrangler_creds import discover

    disc = discover()
    info = disc.public_dict()
    if disc.error:
        console.print(f"[red]{disc.error}[/red]")
    else:
        console.print(
            f"[green]Wrangler[/green] {info['email'] or '(logged in)'} "
            f"auth={info['auth_type'] or info['token_type']} "
            f"clean_env={info['used_clean_env']}"
        )
    if info["env_overrides"]:
        kind = info.get("env_token_kind") or "unknown"
        console.print(
            "[yellow]Env override[/yellow] "
            + ", ".join(info["env_overrides"])
            + f" (kind={kind}) — ignored for discovery (R2 dashboard tokens hijack Wrangler)."
        )
    table = Table(title="Wrangler accounts")
    table.add_column("account")
    table.add_column("id")
    table.add_column("Workers AI")
    table.add_column("R2")
    for a in info["accounts"]:
        table.add_row(
            a["name"] or "—",
            a["id"],
            a["ai_status"] + (f" {a['ai_dims']}d" if a.get("ai_dims") else ""),
            a["r2_status"]
            + (f" {len(a['r2_buckets'])} buckets" if a.get("r2_buckets") else ""),
        )
    if info["accounts"]:
        console.print(table)
    if not disc.account_with_r2():
        console.print(
            "[dim]R2 S3 keys are not taken from Wrangler OAuth. "
            "Keep R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY from an R2 API token "
            "with Object Read & Write.[/dim]"
        )
    if disc.error and not disc.logged_in:
        raise typer.Exit(code=1)


@config_app.command("from-wrangler")
def config_from_wrangler(
    save_token: bool = typer.Option(
        False,
        "--save-token",
        help="Persist the Wrangler OAuth token (it expires; default is runtime lookup).",
    ),
    fill_r2: bool = typer.Option(
        False,
        "--fill-r2",
        help="Copy R2 account/bucket from Wrangler if R2 API works (never copies S3 keys).",
    ),
) -> None:
    """Set Workers AI account from Wrangler. Does not overwrite Mongo or R2 S3 keys."""
    from .wrangler_creds import apply_to_config, discover

    try:
        cfg = Config.load(allow_partial=True)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    disc = discover()
    if not disc.ok:
        console.print(f"[red]{disc.error or 'wrangler discovery failed'}[/red]")
        raise typer.Exit(code=1)
    new_cfg = apply_to_config(cfg, disc, save_token=save_token, fill_r2=fill_r2)
    try:
        path = new_cfg.save(credentials=save_token)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    ai = disc.account_with_ai()
    console.print(f"[green]Saved[/green] {path}")
    console.print(f"  cf_account_id={new_cfg.cf_account_id}")
    console.print(f"  embedding_provider={new_cfg.embedding_provider}")
    if ai:
        console.print(f"  Workers AI probe: {ai.ai_status} dims={ai.ai_dims}")
    if save_token:
        console.print("  cf_api_token: saved (OAuth tokens expire; prefer runtime lookup)")
    else:
        console.print("  cf_api_token: not saved — embeddings will call `wrangler auth token`")


# ── shared loader ───────────────────────────────────────────────────────
def _store() -> MemoryStore:
    try:
        return MemoryStore(Config.load())
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc


def _run(fn, *args, **kwargs):
    """Call a store method, translating NotFound/StoreError into clean exits."""
    try:
        return fn(*args, **kwargs)
    except NotFound as exc:
        console.print(f"[red]Not found: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    except StoreError as exc:
        console.print(f"[red]Store error: {exc}[/red]")
        raise typer.Exit(code=1) from exc


def _org_service() -> OrganizationService:
    def audit_callback(**kwargs) -> None:
        try:
            from .web.audit import AuditEvent, AuditStore
            AuditStore(Config.load(allow_partial=True)).record(
                AuditEvent(actor_kind="system", actor_name="cli", **kwargs)
            )
        except Exception:  # noqa: BLE001 — best-effort audit must not break CLI operations
            pass

    return OrganizationService(_store(), audit=audit_callback)


def _org_run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except OrganizationServiceError as exc:
        console.print(f"[red]Organization error: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    except (ValueError, StoreError) as exc:
        console.print(f"[red]Organization error: {exc}[/red]")
        raise typer.Exit(code=1) from exc


def _parse_json_object(value: Optional[str]) -> Optional[dict]:
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"invalid JSON object: {exc}") from exc
    if not isinstance(parsed, dict):
        raise typer.BadParameter("expected a JSON object")
    return parsed


def _parse_metadata(metadata_json: Optional[str]) -> Optional[dict]:
    """Parse --metadata JSON string, with clean error handling."""
    if not metadata_json:
        return None
    try:
        return json.loads(metadata_json)
    except json.JSONDecodeError as exc:
        console.print(f"[red]Invalid JSON for --metadata: {exc}[/red]")
        raise typer.Exit(code=1) from exc


# ── store ───────────────────────────────────────────────────────────────
@app.command()
def store(
    content: str = typer.Option(..., "--content", "-c", help="Memory body (markdown)."),
    title: Optional[str] = typer.Option(None, "--title", "-t"),
    type: str = typer.Option(
        "note",
        "--type",
        help="note|fact|decision|task|preference|reference|code|conversation",
    ),
    tag: List[str] = typer.Option([], "--tag", help="Tag (repeatable)."),
    scope: Optional[str] = typer.Option(
        None, "--scope", help="global|project|agent|user"
    ),
    project: Optional[str] = typer.Option(None, "--project", help="Legacy workspace name; conflicts with --workspace if different."),
    workspace: Optional[str] = typer.Option(None, "--workspace", help="Workspace slug or retained project alias."),
    agent: Optional[str] = typer.Option(None, "--agent"),
    source: Optional[str] = typer.Option(None, "--source"),
    importance: Optional[str] = typer.Option(None, "--importance", help="normal, important or critical"),
    pinned: Optional[bool] = typer.Option(None, "--pin/--unpin"),
    expires_at: Optional[str] = typer.Option(None, "--expires-at", help="ISO timestamp with timezone"),
    metadata_json: Optional[str] = typer.Option(
        None, "--metadata", help="JSON object of extra metadata."
    ),
) -> None:
    """Store a new memory."""
    metadata = _parse_metadata(metadata_json)
    result = _run(
        _store().store,
        content=content,
        title=title,
        type=type,
        tags=tag or None,
        scope=scope,
        project=project if project is not None else (_auto_project() if workspace is None else None),
        workspace=workspace,
        agent=agent or _auto_agent(),
        source=source,
        importance=importance, pinned=pinned, expires_at=expires_at,
        metadata=metadata,
    )
    _print_json(result)


@app.command()
def context(
    task: str = typer.Argument(...),
    workspace: Optional[str] = typer.Option(None, "--workspace"),
    project: Optional[str] = typer.Option(None, "--project"),
    token_budget: int = typer.Option(3000, "--token-budget", min=256, max=16000),
) -> None:
    """Get cited excerpts using a workspace, legacy project or local binding."""
    from .context import build_context, ContextInputError
    from .organization import OrganizationValidationError
    try:
        result = _run(build_context, _store(), task, workspace=workspace,
                      project=project, token_budget=token_budget, local_selection=True)
    except (ContextInputError, OrganizationValidationError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _print_json(result)


@app.command()
def search(
    query: str = typer.Argument("", help="Search query (empty = recent)."),
    tag: List[str] = typer.Option([], "--tag"),
    scope: Optional[str] = typer.Option(None, "--scope"),
    project: Optional[str] = typer.Option(None, "--project", help="Legacy workspace filter."),
    workspace: Optional[str] = typer.Option(None, "--workspace", help="Workspace slug, alias, or __unassigned__."),
    tag_match: str = typer.Option("any", "--tag-match", help="any (OR, default) or all (AND)."),
    type: Optional[str] = typer.Option(None, "--type"),
    limit: int = typer.Option(20, "--limit"),
    mode: str = typer.Option(
        "hybrid",
        "--mode",
        help="keyword | semantic | hybrid (default hybrid).",
    ),
    table: bool = typer.Option(
        True, "--table/--json", help="Pretty table vs raw JSON."
    ),
) -> None:
    """Search memories (keyword, semantic, or hybrid)."""
    mode_v = (mode or "hybrid").strip().lower()
    if mode_v not in ("keyword", "semantic", "hybrid"):
        mode_v = "hybrid"
    results = _run(
        _store().search,
        query,
        tags=tag or None,
        scope=scope,
        project=project,
        workspace=workspace,
        tag_match=tag_match,
        type=type,
        limit=limit,
        mode=mode_v,
    )
    if table:
        _print_results_table(results)
    else:
        _print_json(results)


# ── get ─────────────────────────────────────────────────────────────────
@app.command()
def get(
    memory_id: str = typer.Argument(..., help="Memory id."),
    metadata_only: bool = typer.Option(
        False, "--metadata-only", help="Skip R2 content fetch."
    ),
) -> None:
    """Get a memory (metadata + content from R2 by default)."""
    result = _run(_store().get, memory_id, include_content=not metadata_only)
    _print_json(result)


# ── download ────────────────────────────────────────────────────────────
@app.command()
def download(
    memory_id: str = typer.Argument(...),
    url: bool = typer.Option(
        False, "--url", help="Return a presigned URL instead of the body."
    ),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Write .md to this file (default: stdout)."
    ),
) -> None:
    """Download a memory's .md content (or a presigned URL)."""
    result = _run(_store().download, memory_id, url=url)
    if url:
        _print_json(result)
        return
    md = result["markdown"]
    if out:
        out.write_text(md, encoding="utf-8")
        console.print(f"[green]Wrote {len(md)} bytes to {out}[/green]")
    else:
        sys.stdout.write(md)


# ── update ──────────────────────────────────────────────────────────────
@app.command()
def update(
    memory_id: str = typer.Argument(...),
    content: Optional[str] = typer.Option(None, "--content", "-c"),
    title: Optional[str] = typer.Option(None, "--title", "-t"),
    type: Optional[str] = typer.Option(None, "--type"),
    tag: Optional[List[str]] = typer.Option(None, "--tag"),
    scope: Optional[str] = typer.Option(None, "--scope"),
    project: Optional[str] = typer.Option(None, "--project", help="Legacy workspace assignment."),
    workspace: Optional[str] = typer.Option(None, "--workspace", help="Workspace slug or retained project alias."),
    agent: Optional[str] = typer.Option(None, "--agent"),
    source: Optional[str] = typer.Option(None, "--source"),
    importance: Optional[str] = typer.Option(None, "--importance", help="normal, important or critical"),
    pinned: Optional[bool] = typer.Option(None, "--pin/--unpin"),
    expires_at: Optional[str] = typer.Option(None, "--expires-at", help="ISO timestamp with timezone"),
    metadata_json: Optional[str] = typer.Option(None, "--metadata"),
) -> None:
    """Update an existing memory (only provided fields change)."""
    metadata = _parse_metadata(metadata_json)
    result = _run(
        _store().update,
        memory_id,
        content=content,
        title=title,
        type=type,
        tags=tag,
        scope=scope,
        project=project,
        workspace=workspace,
        agent=agent,
        source=source,
        importance=importance, pinned=pinned, expires_at=expires_at,
        metadata=metadata,
    )
    _print_json(result)


# ── delete ──────────────────────────────────────────────────────────────
@app.command()
def delete(
    memory_id: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Delete a memory from both MongoDB and R2."""
    if not yes:
        if not typer.confirm(f"Delete memory {memory_id}?"):
            raise typer.Exit(code=0)
    result = _run(_store().delete, memory_id)
    _print_json(result)


# ── archive / unarchive / purge ─────────────────────────────────────────
@app.command()
def archive(
    memory_id: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Archive a memory (soft-delete; content is kept and recoverable)."""
    if not yes:
        if not typer.confirm(f"Archive memory {memory_id}?"):
            raise typer.Exit(code=0)
    _print_json(_run(_store().archive, memory_id))


@app.command()
def unarchive(memory_id: str = typer.Argument(...)) -> None:
    """Restore an archived memory to the active set."""
    _print_json(_run(_store().unarchive, memory_id))


@app.command()
def purge(
    older_than: Optional[int] = typer.Option(
        None, "--older-than", help="Only purge memories archived more than N days ago."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Permanently delete archived memories."""
    if not yes:
        if not typer.confirm("Permanently delete archived memories?"):
            raise typer.Exit(code=0)
    from datetime import datetime, timedelta, timezone

    before = (
        datetime.now(timezone.utc) - timedelta(days=older_than)
        if older_than and older_than > 0
        else None
    )

    def _do() -> int:
        return _store().purge_archived(before=before)

    _print_json({"purged": _run(_do)})


# ── tags ────────────────────────────────────────────────────────────────
@app.command("tags")
def tags_cmd(json_out: bool = typer.Option(False, "--json")) -> None:
    """List tags with counts."""
    rows = _run(_store().list_tags)
    if json_out:
        _print_json(rows)
        return
    if not rows:
        console.print("[yellow]No tags.[/yellow]")
        return
    t = Table(show_lines=False, header_style="bold cyan")
    t.add_column("tag")
    t.add_column("count", justify="right")
    for r in rows:
        t.add_row(str(r.get("tag")), str(r.get("count")))
    console.print(t)


@app.command("tag-rename")
def tag_rename(
    old: str = typer.Argument(...),
    new: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Rename (or merge) a tag across all memories."""
    if not yes and not typer.confirm(f"Rename tag {old!r} → {new!r} across all memories?"):
        raise typer.Exit(code=0)
    if OrganizationService.enabled():
        console.print("[yellow]Deprecated alias: use tag-merge for registry-aware resumable behavior.[/yellow]")
        result = _org_run(_org_service().remove_tag, old, action="merge", target_value=new,
                          idempotency_key=f"cli-tag-rename:{old}:{new}")
        _print_json(result)
        return
    count = _run(_store().rename_tag, old, new)
    console.print(f"[green]Updated {count} memor{'y' if count == 1 else 'ies'}.[/green]")


@app.command("tag-delete")
def tag_delete(
    tag: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Remove a tag from all memories."""
    if not yes and not typer.confirm(f"Remove tag {tag!r} from all memories?"):
        raise typer.Exit(code=0)
    if OrganizationService.enabled():
        console.print("[yellow]Deprecated alias: use tag-detach for registry-aware resumable behavior.[/yellow]")
        result = _org_run(_org_service().remove_tag, tag, action="detach",
                          idempotency_key=f"cli-tag-delete:{tag}")
        _print_json(result)
        return
    count = _run(_store().delete_tag, tag)
    console.print(f"[green]Updated {count} memor{'y' if count == 1 else 'ies'}.[/green]")


# ── workspace organization management ───────────────────────────────────
def _change_binding(workspace: str, local: bool, remote: Optional[str], remove: bool):
    from .workspace_bindings import change
    try:
        result = change(workspace, local=local, remote=remote, remove=remove)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _print_json(result)


@app.command("workspace-resolve")
def workspace_resolve() -> None:
    """Preview the local binding without connecting to Memory or checking permissions."""
    from .workspace_bindings import resolve, BindingError
    try:
        selected = resolve()
    except BindingError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if selected is None:
        raise typer.BadParameter("No workspace binding. Run memory workspace-bind")
    _print_json({"workspace": selected[0], "reason": selected[1]})


@app.command("workspace-bind")
def workspace_bind(
    workspace: str,
    local: bool = typer.Option(False, "--local", help="Bind only this checkout or directory."),
    remote: Optional[str] = typer.Option(None, "--remote", help="Repository URL instead of origin."),
) -> None:
    """Map the current repository to a workspace on this machine."""
    _change_binding(workspace, local, remote, False)


@app.command("workspace-unbind")
def workspace_unbind(
    workspace: str,
    local: bool = typer.Option(False, "--local"),
    remote: Optional[str] = typer.Option(None, "--remote"),
) -> None:
    """Remove one workspace binding using the same options used to create it."""
    _change_binding(workspace, local, remote, True)


@app.command("workspaces")
def workspaces_cmd(include_archived: bool = typer.Option(False, "--include-archived")) -> None:
    """List registered workspaces visible to this local client."""
    _print_json(_org_run(_org_service().list_workspaces, include_archived=include_archived))


@app.command("workspace-create")
def workspace_create_cmd(
    slug: str = typer.Argument(...), name: str = typer.Option(..., "--name"),
    description: str = typer.Option("", "--description"), color: Optional[str] = typer.Option(None, "--color"),
    icon: Optional[str] = typer.Option(None, "--icon"), pin_tag: List[str] = typer.Option([], "--pin-tag"),
    default_tag: List[str] = typer.Option([], "--default-tag"), default_scope: Optional[str] = typer.Option(None, "--default-scope"),
) -> None:
    """Create a workspace (slugs normalize to lowercase kebab form)."""
    _print_json(_org_run(_org_service().create_workspace, slug, name, description=description, color=color,
                         icon=icon, pinned_tags=pin_tag, default_tags=default_tag, default_scope=default_scope))


@app.command("workspace-show")
def workspace_show_cmd(slug: str = typer.Argument(...)) -> None:
    """Show a workspace by canonical slug or retained project alias."""
    _print_json(_org_run(_org_service().get_workspace, slug))


@app.command("workspace-edit")
def workspace_edit_cmd(
    slug: str = typer.Argument(...), name: Optional[str] = typer.Option(None, "--name"),
    description: Optional[str] = typer.Option(None, "--description"), color: Optional[str] = typer.Option(None, "--color"),
    icon: Optional[str] = typer.Option(None, "--icon"), pin_tag: Optional[List[str]] = typer.Option(None, "--pin-tag"),
    default_tag: Optional[List[str]] = typer.Option(None, "--default-tag"), default_scope: Optional[str] = typer.Option(None, "--default-scope"),
) -> None:
    """Edit workspace metadata and defaults; identifiers remain immutable."""
    updates = {"name": name, "description": description, "color": color, "icon": icon,
               "pinned_tags": pin_tag, "default_tags": default_tag, "default_scope": default_scope}
    if not any(value is not None for value in updates.values()):
        raise typer.BadParameter("provide at least one field to edit")
    _print_json(_org_run(_org_service().update_workspace, slug, updates))


@app.command("workspace-archive")
def workspace_archive_cmd(slug: str = typer.Argument(...), yes: bool = typer.Option(False, "--yes", "-y")) -> None:
    """Archive a workspace definition without changing memory lifecycle."""
    if not yes and not typer.confirm(f"Archive workspace {slug!r}?"):
        raise typer.Exit(code=0)
    _print_json(_org_run(_org_service().set_workspace_archived, slug, True))


@app.command("workspace-unarchive")
def workspace_unarchive_cmd(slug: str = typer.Argument(...)) -> None:
    """Restore an archived workspace definition."""
    _print_json(_org_run(_org_service().set_workspace_archived, slug, False))


@app.command("workspace-remove")
def workspace_remove_cmd(
    slug: str = typer.Argument(...), action: str = typer.Option(..., "--action", help="archive|reassign|unassign"),
    target: Optional[str] = typer.Option(None, "--target"), dry_run: bool = typer.Option(False, "--dry-run"),
    idempotency_key: str = typer.Option(..., "--key", help="Stable key reused to continue/retry this operation."),
    batch_size: int = typer.Option(100, "--batch-size", min=1, max=250), yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Dry-run or continue a resumable workspace archive/reassign/unassign operation."""
    if not dry_run and not yes and not typer.confirm(f"Run workspace {action} operation for {slug!r}?"):
        raise typer.Exit(code=0)
    result = _org_run(_org_service().remove_workspace, slug, action=action, target=target, dry_run=dry_run,
                      idempotency_key=idempotency_key, batch_size=batch_size)
    _print_json(result)
    if isinstance(result, dict) and result.get("has_more"):
        console.print("[yellow]Batch incomplete; repeat this command with the same --key to resume.[/yellow]")


@app.command("tag-registry")
def tag_registry_cmd() -> None:
    """List registered tags (the legacy `tags` command continues to show memory counts)."""
    _print_json(_org_run(_org_service().list_tags))


@app.command("tag-create")
def tag_create_cmd(label: str = typer.Argument(...), slug: Optional[str] = typer.Option(None, "--slug"),
                   description: str = typer.Option("", "--description"), color: Optional[str] = typer.Option(None, "--color")) -> None:
    """Create a registry tag; its immutable slug is Unicode-normalized."""
    _print_json(_org_run(_org_service().create_tag, label, slug=slug, description=description, color=color))


@app.command("tag-edit")
def tag_edit_cmd(slug: str = typer.Argument(...), label: Optional[str] = typer.Option(None, "--label"),
                 description: Optional[str] = typer.Option(None, "--description"), color: Optional[str] = typer.Option(None, "--color")) -> None:
    """Edit a tag's label, description, or color without changing its slug."""
    updates = {"label": label, "description": description, "color": color}
    if not any(value is not None for value in updates.values()):
        raise typer.BadParameter("provide at least one field to edit")
    _print_json(_org_run(_org_service().update_tag, slug, updates))


@app.command("tag-archive")
def tag_archive_cmd(slug: str = typer.Argument(...), dry_run: bool = typer.Option(False, "--dry-run"),
                    yes: bool = typer.Option(False, "--yes", "-y")) -> None:
    """Archive a registry tag (existing memory references remain intact)."""
    if not dry_run and not yes and not typer.confirm(f"Archive tag {slug!r}?"):
        raise typer.Exit(code=0)
    _print_json(_org_run(_org_service().remove_tag, slug, action="archive", dry_run=dry_run))


@app.command("tag-merge")
def tag_merge_cmd(source: str = typer.Argument(...), target: str = typer.Argument(...),
                  dry_run: bool = typer.Option(False, "--dry-run"), idempotency_key: str = typer.Option(..., "--key"),
                  batch_size: int = typer.Option(100, "--batch-size", min=1, max=250),
                  yes: bool = typer.Option(False, "--yes", "-y")) -> None:
    """Dry-run or continue a resumable registry tag merge."""
    if not dry_run and not yes and not typer.confirm(f"Merge tag {source!r} into {target!r}?"):
        raise typer.Exit(code=0)
    result = _org_run(_org_service().remove_tag, source, action="merge", target_value=target, dry_run=dry_run,
                      idempotency_key=idempotency_key, batch_size=batch_size)
    _print_json(result)
    if isinstance(result, dict) and result.get("has_more"):
        console.print("[yellow]Batch incomplete; repeat this command with the same --key to resume.[/yellow]")


@app.command("tag-detach")
def tag_detach_cmd(slug: str = typer.Argument(...), dry_run: bool = typer.Option(False, "--dry-run"),
                   idempotency_key: str = typer.Option(..., "--key"), batch_size: int = typer.Option(100, "--batch-size", min=1, max=250),
                   yes: bool = typer.Option(False, "--yes", "-y")) -> None:
    """Dry-run or continue removing a tag from memories and organization references."""
    if not dry_run and not yes and not typer.confirm(f"Detach tag {slug!r} everywhere?"):
        raise typer.Exit(code=0)
    result = _org_run(_org_service().remove_tag, slug, action="detach", dry_run=dry_run,
                      idempotency_key=idempotency_key, batch_size=batch_size)
    _print_json(result)
    if isinstance(result, dict) and result.get("has_more"):
        console.print("[yellow]Batch incomplete; repeat this command with the same --key to resume.[/yellow]")


@app.command("views")
def views_cmd() -> None:
    """List private views you own and shared views in accessible workspaces."""
    _print_json(_org_run(_org_service().list_views))


@app.command("view-create")
def view_create_cmd(name: str = typer.Argument(...), visibility: str = typer.Option("private", "--visibility"),
                   workspace: Optional[str] = typer.Option(None, "--workspace"), filters_json: Optional[str] = typer.Option(None, "--filters", help="Validated filter JSON object.")) -> None:
    """Create a private saved view or a workspace-shared view (requires workspace:manage)."""
    _print_json(_org_run(_org_service().create_view, name, visibility=visibility, workspace=workspace,
                         filters=_parse_json_object(filters_json)))


@app.command("view-update")
def view_update_cmd(view_id: str = typer.Argument(...), name: Optional[str] = typer.Option(None, "--name"),
                   filters_json: Optional[str] = typer.Option(None, "--filters", help="Replacement validated filter JSON object.")) -> None:
    """Update an owned private view; updating a shared view requires workspace:manage."""
    if name is None and filters_json is None:
        raise typer.BadParameter("provide --name and/or --filters")
    _print_json(_org_run(_org_service().update_view, view_id, name=name, filters=_parse_json_object(filters_json)))


@app.command("view-delete")
def view_delete_cmd(view_id: str = typer.Argument(...), yes: bool = typer.Option(False, "--yes", "-y")) -> None:
    """Delete an owned private view or a managed shared view."""
    if not yes and not typer.confirm(f"Delete saved view {view_id!r}?"):
        raise typer.Exit(code=0)
    _print_json(_org_run(_org_service().delete_view, view_id))


# ── list ────────────────────────────────────────────────────────────────
@app.command("list")
def list_cmd(
    tag: List[str] = typer.Option([], "--tag"),
    scope: Optional[str] = typer.Option(None, "--scope"),
    project: Optional[str] = typer.Option(None, "--project", help="Legacy workspace filter."),
    workspace: Optional[str] = typer.Option(None, "--workspace", help="Workspace slug, alias, or __unassigned__."),
    tag_match: str = typer.Option("any", "--tag-match", help="any (OR, default) or all (AND)."),
    type: Optional[str] = typer.Option(None, "--type"),
    archived: bool = typer.Option(
        False, "--archived", help="List archived memories instead of active ones."
    ),
    limit: int = typer.Option(50, "--limit"),
    table: bool = typer.Option(True, "--table/--json"),
) -> None:
    """List memories by filter (newest first)."""
    results = _run(
        _store().list,
        tags=tag or None,
        scope=scope,
        project=project,
        workspace=workspace,
        tag_match=tag_match,
        type=type,
        limit=limit,
        status="archived" if archived else "active",
    )
    if table:
        _print_results_table(results)
    else:
        _print_json(results)


@app.command("bulk")
def bulk_cmd(
    memory_ids: List[str] = typer.Argument(..., help="Explicit memory IDs to update (maximum 250)."),
    add_tag: List[str] = typer.Option([], "--add-tag", help="Tag to add (repeatable)."),
    remove_tag: List[str] = typer.Option([], "--remove-tag", help="Tag to remove (repeatable)."),
    scope: Optional[str] = typer.Option(None, "--scope"),
    project: Optional[str] = typer.Option(None, "--project", help="Legacy workspace assignment."),
    workspace: Optional[str] = typer.Option(None, "--workspace", help="Workspace slug or retained project alias."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm the explicit ID batch."),
) -> None:
    """Add/remove tags or set scope/workspace on an explicit bounded ID batch."""
    if not memory_ids or len(memory_ids) > 250:
        raise typer.BadParameter("provide between 1 and 250 memory IDs")
    if not (add_tag or remove_tag or scope or project or workspace):
        raise typer.BadParameter("specify at least one tag, scope, project, or workspace change")
    if not yes and not typer.confirm(f"Apply organization changes to {len(memory_ids)} memories?"):
        raise typer.Exit(code=0)
    result = _run(
        _store().bulk_edit,
        memory_ids,
        add_tags=add_tag or None,
        remove_tags=remove_tag or None,
        scope=scope,
        project=project,
        workspace=workspace,
    )
    _print_json(result)


# ── stats ───────────────────────────────────────────────────────────────
@app.command()
def stats() -> None:
    """Show aggregate counts by type / scope / project."""
    _print_json(_run(_store().stats))


# ── token expiry reminders ──────────────────────────────────────────────
@app.command("token-expiry")
def token_expiry_cmd(
    days: int = typer.Option(7, "--days", help="Window in days."),
    notify: bool = typer.Option(
        False, "--notify", help="POST the list to MEMORY_WEBHOOK_URL."
    ),
) -> None:
    """List API tokens expiring within N days (optionally notify a webhook)."""
    import os
    from datetime import datetime, timezone

    from .web.api_tokens import TokenStore

    rows = TokenStore().expiring(days=days)
    if not rows:
        console.print(f"[green]No tokens expiring in the next {days} days.[/green]")
        return

    def _exp(ts: Optional[int]) -> str:
        return (
            datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
            if ts
            else "never"
        )

    t = Table(show_lines=False, header_style="bold cyan")
    t.add_column("name")
    t.add_column("expires")
    t.add_column("scopes")
    for r in rows:
        t.add_row(r.name, _exp(r.expires_at), " ".join(r.scopes))
    console.print(t)

    if notify:
        url = (os.environ.get("MEMORY_WEBHOOK_URL") or "").strip()
        if not url:
            console.print("[yellow]MEMORY_WEBHOOK_URL not set — skipping notify.[/yellow]")
            return
        import json as _json
        import urllib.request

        payload = _json.dumps(
            {
                "event": "token.expiring",
                "days": days,
                "tokens": [r.to_public_dict() for r in rows],
            }
        ).encode()
        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"}
        )
        try:
            urllib.request.urlopen(req, timeout=10)
            console.print("[green]Webhook sent.[/green]")
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Webhook failed: {exc}[/red]")


# ── token usage ─────────────────────────────────────────────────────────
@app.command("token-usage")
def token_usage_cmd(days: int = typer.Option(30, "--days", help="Window in days.")) -> None:
    """Show request counts per token over the last N days."""
    from .web.api_tokens import TokenStore

    store = TokenStore()
    totals = store.usage_totals(days=days)
    if not totals:
        console.print(f"[yellow]No token usage recorded in the last {days} days.[/yellow]")
        return
    names = {t.id: t.name for t in store.list()}
    t = Table(show_lines=False, header_style="bold cyan")
    t.add_column("name")
    t.add_column("requests", justify="right")
    for tid, n in sorted(totals.items(), key=lambda kv: -kv[1]):
        t.add_row(names.get(tid, tid), str(n))
    console.print(t)


# ── legacy SQLite → Mongo ───────────────────────────────────────────────
@app.command("migrate-sqlite")
def migrate_sqlite_cmd(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report what would be imported; write and rename nothing."
    ),
) -> None:
    """Import leftover tokens.db / oauth.db into Mongo, then rename them.

    The server does this on first use too; run it on the host to see the counts.
    A table is imported only while its Mongo collection is empty.
    """
    try:
        db = mongo_db.get_db()
    except mongo_db.StoreUnavailable as exc:
        console.print(f"[red]{exc}[/red] — run `memory setup` first.")
        raise typer.Exit(code=1)
    reports = [
        sqlite_migration.migrate_tokens_db(db, dry_run=dry_run),
        sqlite_migration.migrate_oauth_db(db, dry_run=dry_run),
    ]
    t = Table(show_lines=False, header_style="bold cyan")
    for col in ("file", "table", "rows", "in mongo", "result"):
        t.add_column(col)
    for rep in reports:
        name = Path(rep["path"]).name
        if not rep["present"]:
            t.add_row(name, "—", "—", "—", "not present")
            continue
        if rep.get("error"):
            t.add_row(name, "—", "—", "—", f"[red]{rep['error']}[/red]")
            continue
        for table, entry in rep["tables"].items():
            if entry.get("skipped"):
                result = f"skipped ({entry['skipped']})"
            elif dry_run:
                result = f"would import {entry.get('would_import', 0)}"
            else:
                result = f"imported {entry['imported']}"
            t.add_row(name, table, str(entry["rows"]), str(entry["existing"]), result)
    console.print(t)
    if dry_run:
        console.print("[yellow]Dry run — nothing written or renamed.[/yellow]")
        return
    for rep in reports:
        if rep.get("renamed_to"):
            console.print(f"[green]Renamed[/green] {rep['path']} → {rep['renamed_to']}")


# ── workspace organization migration ───────────────────────────────────
@app.command("migrate-organization")
def migrate_organization_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Analyze and emit a deterministic plan; write nothing."),
    apply_plan: bool = typer.Option(False, "--apply", help="Apply one bounded batch from an approved plan."),
    plan_hash: Optional[str] = typer.Option(None, "--plan-hash", help="Hash returned by the reviewed dry run."),
    resume_job: Optional[str] = typer.Option(None, "--resume", help="Resume a migration by job ID."),
    verify_job: Optional[str] = typer.Option(None, "--verify", help="Run canonical parity checks for a job ID."),
    mapping_file: Optional[Path] = typer.Option(None, "--mapping", help="Reviewed JSON mapping file."),
    batch_size: int = typer.Option(100, "--batch-size", min=1, max=1000, help="Maximum memories per apply batch."),
) -> None:
    """Dry-run, apply, resume, or verify the Mongo-only workspace/tag migration."""
    actions = int(dry_run) + int(apply_plan) + int(resume_job is not None) + int(verify_job is not None)
    if actions != 1:
        raise typer.BadParameter("choose exactly one of --dry-run, --apply, --resume, or --verify")
    if apply_plan and not plan_hash:
        raise typer.BadParameter("--apply requires --plan-hash from a reviewed dry run")
    if not apply_plan and plan_hash:
        raise typer.BadParameter("--plan-hash is only valid with --apply")
    if mapping_file and not mapping_file.is_file():
        raise typer.BadParameter(f"mapping file does not exist: {mapping_file}")
    mapping: Optional[dict] = None
    if mapping_file:
        try:
            mapping = json.loads(mapping_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise typer.BadParameter(f"could not read JSON mapping: {exc}") from exc
        if not isinstance(mapping, dict):
            raise typer.BadParameter("mapping file must contain a JSON object")
    try:
        db = mongo_db.get_db()
        memory_collection = Config.load(allow_partial=True).memory_collection
        if dry_run:
            result = organization_migration.dry_run(db, memory_collection, mapping)
        elif apply_plan:
            result = organization_migration.apply(
                db, plan_hash or "", memory_collection, mapping, batch_size
            )
        elif resume_job:
            if mapping_file:
                raise typer.BadParameter("resume uses the mapping bound to the original plan; omit --mapping")
            result = organization_migration.resume(db, resume_job, batch_size)
        else:
            if mapping_file:
                raise typer.BadParameter("verify uses the mapping bound to the original plan; omit --mapping")
            result = organization_migration.verify(db, verify_job or "")
    except mongo_db.StoreUnavailable as exc:
        console.print(f"[red]{exc}[/red] — run `memory setup` first.")
        raise typer.Exit(code=1) from exc
    except (ValueError, OSError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    try:
        from .web.audit import AuditEvent, AuditStore

        audit_action = "dry_run" if dry_run else "apply" if apply_plan else "resume" if resume_job else "verify"
        AuditStore(Config.load(allow_partial=True)).record(AuditEvent(
            actor_kind="system", actor_name="cli",
            action=f"organization.migration.{audit_action}",
            resource_type="organization_migration",
            resource_id=(result.get("job_id") or result.get("plan_hash") or plan_hash),
            details={"state": result.get("state"), "ready": result.get("ready"),
                     "processed": result.get("processed"), "batch_size": batch_size},
        ))
    except Exception:  # noqa: BLE001 — auditing must not change migration outcome
        pass
    console.print_json(data=json.dumps(result, ensure_ascii=False, default=str))


# ── embeddings ──────────────────────────────────────────────────────────
@app.command("embed-backfill")
def embed_backfill_cmd(
    limit: Optional[int] = typer.Option(None, "--limit", help="Max memories to process."),
) -> None:
    """Embed memories missing an embedding (needs embedding_provider=cloudflare)."""
    res = _run(_store().embed_backfill, limit=limit)
    if not res.get("configured"):
        console.print(
            '[yellow]Embeddings off — set embedding_provider = "cloudflare" '
            "and a Cloudflare API token in Settings.[/yellow]"
        )
        return
    console.print(f"[green]Embedded {res['embedded']} of {res['total']}[/green]")


@app.command("embed-test")
def embed_test_cmd() -> None:
    """Verify the embedding provider + keys by embedding a probe string."""
    from .config import Config
    from .embeddings import diagnose

    res = diagnose(Config.load(allow_partial=True))
    console.print(f"[{'green' if res['ok'] else 'red'}]{res['message']}[/]")
    if not res["ok"]:
        raise typer.Exit(code=1)


@app.command("duplicates")
def duplicates_cmd(
    threshold: float = typer.Option(0.9, "--threshold", "-t", help="Cosine threshold 0–1."),
    limit: int = typer.Option(50, "--limit", help="Max groups."),
) -> None:
    """Find near-duplicate memories (needs semantic search configured)."""
    groups = _run(_store().duplicates, threshold=threshold, limit=limit)
    if not groups:
        console.print("No duplicate groups found.")
        return
    for i, g in enumerate(groups, 1):
        console.print(f"[bold]#{i}[/bold] " + ", ".join(str(x) for x in g["ids"]))


@app.command("merge")
def merge_cmd(
    keep_id: str = typer.Argument(..., help="Memory id to keep."),
    merge_ids: List[str] = typer.Argument(..., help="Duplicate ids to merge in."),
) -> None:
    """Merge duplicates into keep_id (union tags/links; archive the rest)."""
    res = _run(_store().merge, keep_id, list(merge_ids))
    console.print(f"[green]Kept {res['kept']}; merged {res['count']}[/green]")


# ── export / import (backup) ────────────────────────────────────────────
@app.command("export")
def export_cmd(
    out: Optional[str] = typer.Option(None, "--out", "-o", help="Output zip path."),
) -> None:
    """Export all memories to a zip (index.json + memories/<id>.md)."""
    from datetime import datetime

    from .backup import BackupError, export_bytes

    try:
        data = export_bytes(Config.load())
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    except BackupError as exc:
        console.print(f"[red]Export failed: {exc}[/red]")
        raise typer.Exit(code=1)
    if not out:
        out = f"memory-export-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    path = Path(out)
    path.write_bytes(data)
    console.print(f"[green]Exported {len(data):,} bytes → {path}[/green]")


@app.command("import")
def import_cmd(path: str = typer.Argument(..., help="Export zip to import.")) -> None:
    """Import memories from a zip (skips ids that already exist)."""
    from .backup import BackupError, import_bytes

    p = Path(path)
    if not p.exists():
        console.print(f"[red]File not found: {p}[/red]")
        raise typer.Exit(code=1)
    try:
        res = import_bytes(Config.load(), p.read_bytes())
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    except BackupError as exc:
        console.print(f"[red]Import rejected: {exc}[/red]")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Imported {res['count']}[/green] · "
        f"skipped {len(res['skipped'])} · errors {len(res['errors'])}"
    )
    if res["errors"]:
        _print_json(res["errors"][:20])


# ── repair (read-only integrity report) ─────────────────────────────────
@app.command("repair")
def repair_cmd(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--apply",
        help="Report only (default); --apply permits journal recovery.",
    ),
    recover_mutations: bool = typer.Option(
        False,
        "--recover-mutations",
        help="Resolve pending R2 update journals by matching recorded body hashes.",
    ),
) -> None:
    """Report integrity or explicitly recover deterministic pending mutations."""
    if recover_mutations and dry_run:
        console.print("[red]Use --apply with --recover-mutations to change data.[/red]")
        raise typer.Exit(code=2)
    if not dry_run and not recover_mutations:
        console.print(
            "[red]--apply requires --recover-mutations; other repairs are not implemented.[/red]"
        )
        raise typer.Exit(code=2)
    if recover_mutations:
        result = _run(_store().recover_mutations)
        _print_json(result)
    report = _run(_store().repair_report)
    _print_json(report)
    if report["consistent"]:
        console.print("[green]Index and R2 are consistent.[/green]")
    else:
        console.print(
            f"[yellow]{len(report['missing_objects'])} missing · "
            f"{len(report['etag_mismatch'])} etag mismatches · "
            f"{len(report['orphan_objects'])} orphans[/yellow]"
        )


# ── history / restore ───────────────────────────────────────────────────
@app.command("history")
def history_cmd(memory_id: str = typer.Argument(...)) -> None:
    """List a memory's version history (newest first)."""
    rows = _run(_store().history, memory_id)
    if not rows:
        console.print("[yellow]No history for this memory.[/yellow]")
        return
    t = Table(show_lines=False, header_style="bold cyan")
    t.add_column("version", justify="right")
    t.add_column("title")
    t.add_column("saved_at")
    for r in rows:
        t.add_row(
            str(r.get("version")), str(r.get("title") or ""), str(r.get("saved_at") or "")
        )
    console.print(t)


@app.command("restore")
def restore_cmd(
    memory_id: str = typer.Argument(...),
    version: int = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Restore a past version as the current memory."""
    if not yes and not typer.confirm(f"Restore {memory_id} to version {version}?"):
        raise typer.Exit(code=0)
    _print_json(_run(_store().restore, memory_id, version))


# ── links ───────────────────────────────────────────────────────────────
@app.command()
def link(memory_id: str = typer.Argument(...), related_id: str = typer.Argument(...)) -> None:
    """Link a memory to another (directed, stored as related_ids)."""
    _print_json(_run(_store().link, memory_id, related_id))


@app.command()
def unlink(memory_id: str = typer.Argument(...), related_id: str = typer.Argument(...)) -> None:
    """Remove a link between two memories."""
    _print_json(_run(_store().unlink, memory_id, related_id))


@app.command()
def related(memory_id: str = typer.Argument(...)) -> None:
    """List memories linked to this one (outgoing + incoming)."""
    rows = _run(_store().related, memory_id)
    if not rows:
        console.print("[yellow]No links.[/yellow]")
        return
    _print_results_table(rows)


@app.command()
def graph(json_out: bool = typer.Option(False, "--json")) -> None:
    """Show the memory link graph (nodes + edges)."""
    g = _run(_store().graph)
    if json_out:
        _print_json(g)
        return
    console.print(
        f"[green]{len(g['nodes'])} nodes · {len(g['edges'])} edges[/green]"
    )


# ── output helpers ──────────────────────────────────────────────────────
def _print_json(obj) -> None:
    console.print_json(data=obj, default=str)


def _print_results_table(results: List[dict]) -> None:
    if not results:
        console.print("[yellow]No memories found.[/yellow]")
        return
    t = Table(show_lines=False, header_style="bold cyan")
    t.add_column("id", overflow="fold", max_width=14)
    t.add_column("type", max_width=11)
    t.add_column("scope", max_width=8)
    t.add_column("title / snippet", overflow="fold")
    t.add_column("tags", overflow="fold", max_width=24)
    for r in results:
        snippet = r.get("snippet") or r.get("title") or ""
        t.add_row(
            r.get("id", "")[:12],
            r.get("type", ""),
            r.get("scope", ""),
            snippet,
            ", ".join(r.get("tags", []) or []),
        )
    console.print(t)
    console.print(
        f"[dim]{len(results)} memor{'y' if len(results) == 1 else 'ies'}.[/dim]"
    )


# ── Phase 5: mirror / notes / telegram ──────────────────────────────────
@app.command("mirror-export")
def mirror_export_cmd(
    dest: str = typer.Argument(..., help="Directory to write memories/<id>.md into."),
    commit: bool = typer.Option(False, "--commit", help="git add + commit if dest is a git repo."),
) -> None:
    """Export memories as a markdown folder (Obsidian/git mirror)."""
    from .mirror import export_dir, git_commit

    try:
        res = export_dir(_store(), Path(dest))
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    console.print(f"[green]Wrote {res['count']} files → {res['dir']}[/green]")
    if commit:
        msg = git_commit(Path(dest))
        console.print(msg or "[yellow]not a git repo; skipped commit[/yellow]")


@app.command("mirror-import")
def mirror_import_cmd(
    src: str = typer.Argument(..., help="Directory with memories/<id>.md (or loose .md files)."),
) -> None:
    """Import a markdown mirror (skips ids that already exist)."""
    from .mirror import import_dir

    try:
        res = import_dir(_store(), Path(src))
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Imported {res['count']}[/green] · skipped {len(res['skipped'])} · errors {len(res['errors'])}"
    )


@app.command("import-notes")
def import_notes_cmd(
    path: str = typer.Argument(..., help="bookmarks.html, .md, vault dir, or Notion zip."),
) -> None:
    """Import Obsidian/Notion markdown or Netscape bookmarks."""
    from .notes_import import import_notes

    try:
        res = import_notes(_store(), Path(path))
    except (ConfigError, FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Imported {res['count']}[/green] · skipped {len(res.get('skipped') or [])} · errors {len(res.get('errors') or [])}"
    )


@app.command("telegram-run")
def telegram_run_cmd(
    poll: float = typer.Option(2.0, "--poll", help="Seconds between gateway polls."),
) -> None:
    """Poll telegram-gateway and store /remember messages as memories."""
    from .telegram_capture import TelegramError, run_forever

    try:
        run_forever(poll_sec=poll)
    except TelegramError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


# ── auto-detection helpers ──────────────────────────────────────────────
def _auto_project() -> Optional[str]:
    """Derive a project id from cwd basename if not specified."""
    try:
        return Path.cwd().name or None
    except OSError:
        return None


def _auto_agent() -> Optional[str]:
    """Best-effort agent name from env."""
    for key in ("MEMORY_AGENT", "LLM_TOOL", "AGENT_NAME"):
        val = os.environ.get(key)
        if val:
            return val
    return None


from . import product_cli, capture as capture_commands, system_backup

product_cli.register(app, lambda: _store())
system_backup.register_cli(app, lambda: MemoryStore(Config.load(), recovery=True))
capture_commands.register_cli(app, lambda: _store())


# ── entry point ─────────────────────────────────────────────────────────
def main() -> None:
    app()


if __name__ == "__main__":
    main()
